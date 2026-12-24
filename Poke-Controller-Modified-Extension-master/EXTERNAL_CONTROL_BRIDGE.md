# Claude Code 外部操作ブリッジ（ExternalControlBridge）

Claude Code（や任意のローカルプログラム）が、ComputerUse で PokeCon の画面を
クリックする代わりに、Switch へのボタン入力・スティック入力、Commands の
Start / Stop / Reload、カメラ映像のフレーム取得を直接行うための仕組みです。

- PokeCon 側: `SerialController/ExternalControlBridge.py`（Window.py から組み込み）
- 操作側 CLI: `pokecon_ctl.py`（標準ライブラリのみ。どの Python でも動く）
- 操作対象: 主画面（既定）と、「2画面」ボタンで開く副画面（`--pane 2`。2026-11-02 追加。`status` / `frame` / `select` / `start` は実機確認済み、`press` 単体・hold 解放・閉じた後は未確認。下記「副画面を操作する」）
- ポップアップ: PokeCon が出すダイアログの一覧と、ボタン名での応答（`dialogs` / `dialog-answer`。2026-11-02 追加。ネイティブのダイアログ「Commands録画の保存」の一覧と「はい」での応答は実機確認済み（09:48）。Tk ダイアログ・起動直後のポップアップ中の ON は未確認。下記「ポップアップを一覧・応答する」）
- ダイアログ側の実装: `SerialController/ExternalControlDialogs.py`（Tk の Toplevel と Win32 の `#32770` を扱う）
- 再起動と副画面の開閉: `restart`（確認ポップアップは `dialog-answer` で明示的に答える）、`pane-open` / `pane-close` / `pane-state`（2026-11-02 追加・実機未確認。下記「再起動と副画面の開閉」）

## 有効化と保護

ブリッジは **PokeCon で有効化されている間だけ** 動きます。

| 保護 | 内容 |
| --- | --- |
| 起動時は常に OFF | 有効状態は settings.ini などに保存しない。PokeCon を起動するたびに OFF から始まる |
| ON は GUI か、起動中への要求ファイル | Manual Control タブ → Software →「Claude Code操作を許可（127.0.0.1ブリッジ）」。または **起動中の** PokeCon に対して `PokeCon_ブリッジON.bat`（`pokecon_ctl.py on`）。要求ファイルは 120 秒で失効し、PokeCon 起動時には読まないので「起動時は常に OFF」は変わらない（下記） |
| ループバック専用 | 127.0.0.1 の空きポートにだけ bind。他 PC からは到達できない |
| トークン必須 | ON にするたびに 64 桁のランダムトークンを生成。全要求に `X-PokeCon-Token` ヘッダーが必要。OFF → ON で入れ替わる |
| 記述子ファイル | ポートとトークンは `%LOCALAPPDATA%\PokeConModifiedExtension\control_bridge\<PID>.json` にだけ書く。OFF・終了時に削除。死んだ PID の古いファイルは次の ON 時に掃除 |
| 無操作で自動 OFF | GUI のチェックボックスから ON にしたときは Spinbox の値（既定 30 分、0 で無効）。**`PokeCon_ブリッジON.bat` は `--idle-minutes 0` を渡すので自動 OFF なし**（放置中の自動実行で使うため。2026-11-02 ユーザー指示）。自動 OFF が要るときだけ bat の後ろに `--idle-minutes 30` のように付ける（後に書いた値が優先）。自動 OFF ありのときは、要求が来ない時間が続くと OFF になりチェックも外れる |
| 終了時 OFF | 終了が確定した時点（`_exit_now` の終了確認の後、機器を閉じる前）でブリッジを停止し、保持中の入力を解放する。終了確認・録画保存待ちのポップアップが出ている間はブリッジが生きているので `dialogs` / `dialog-answer` で答えられる（2026-11-02 までは `exit()` の最初に停止していた） |
| 実行中 Commands は拒否 | Command が動いている間の入力要求は `409 command_running`（2026-12-24 からマイコンの Command も含む）。`pause_command: true` を明示したときだけ、画面上コントローラーと同じ `request_pause` → 入力 → `resume` を行う（マイコンの Command は一時停止できないので、マクロが動いたまま入力が入る）。待つだけの要求（`seq wait:8000` のように `wait` しか無いもの）は Command 実行中でも通るが、手動優先を取らず配線にも触れないので Command の入力は止まらない（2026-11-02 修正。それ以前は待っている間 Command の送信が止まり、押していた入力が固まった） |
| Serial 未接続は拒否 | `409 serial_closed` |
| 上限 | 1 回の押下 10〜5000 ms、wait は 10 s まで、連打 50 回まで、1 要求 200 ステップ・合計 60 s まで。HOME は 500 ms まで（`allow_long_home` で解除）。HOME のホールドは不可 |
| クライアントから OFF | 作業が終わったら `POST /disable`（CLI: `off`）で自分から OFF にできる |

### bat / CLI から ON にする（起動中の PokeCon）

GUI のチェックボックスを毎回押す代わりに、PokeCon のルートにある
`PokeCon_ブリッジON.bat` をダブルクリック（または `pokecon_ctl.py on`）すると、
**すでに起動している** PokeCon のブリッジが ON になります。

```bash
.venv314\Scripts\python.exe pokecon_ctl.py on
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py on --idle-minutes 0 --wait 20
```

| 項目 | 内容 |
| --- | --- |
| 仕組み | CLI が `%LOCALAPPDATA%\PokeConModifiedExtension\control_bridge\enable_request.json` を書く。起動中の PokeCon は GUI の tick（`ENABLE_REQUEST_POLL_SECONDS` = 2 秒ごと）でこのファイルを見つけ、チェックボックスと同じ経路（`toggle_external_bridge`）で ON にしてチェックも入れる。受け取ったファイルは消す |
| 宛先 | `--pid` / `--profile`（または `POKECON_BRIDGE_PID` / `POKECON_BRIDGE_PROFILE`）を付けるとその PokeCon だけが受け取り、他は無視する。付けない場合は最初に見つけた 1 台が受け取る |
| 失効 | `requested_at` から 120 秒（`ENABLE_REQUEST_MAX_AGE_SECONDS`）を過ぎたファイル、未来の時刻、壊れたファイルは **ON にせず削除**。PokeCon の起動時は読まないので、置き忘れたファイルで次回起動が ON になることはない |
| 自動 OFF | bat は既定で `--idle-minutes 0`（自動 OFF なし）を渡す。bat の引数に `--idle-minutes N` を足すとそれが優先される。`pokecon_ctl.py on` を直接呼ぶときは、付けなければ GUI の Spinbox の値。すでに ON のブリッジにも要求の値が反映される（下記「すでに ON」） |
| 待ち | CLI は `--wait` 秒（既定 15）まで記述子ファイルができるのを待ち、できたら `/status` を返す。誰も受け取らなければ要求ファイルを消して終了コード 2（PokeCon が起動していない、またはこの機能より前に起動した PokeCon） |
| すでに ON | 要求は消費され、`--idle-minutes` があればその値（`0` なら自動 OFF なし）を動いているブリッジに適用して無操作タイマーを延ばす（2026-11-02 以前のビルドではタイマーが延びるだけ）。要求が読まれないまま ON の記述子だけある場合（この機能より前に起動した PokeCon）は `request_consumed: false` と `note` を付けて終了コード 0 で返し、要求ファイルは消す |
| 信頼境界 | 要求ファイルは記述子（トークン）と同じ利用者フォルダーにあるので、新しい攻撃面は増えない。ループバック専用・トークン必須・自動 OFF は従来どおり |
| 確認 | `/status` と記述子の `enabled_by` が `"gui"` か `"request_file"` かで、どちらで ON になったか分かる |

実機確認（2026-11-02 00:59、PokeCon 再起動後・PID 23336）: `PokeCon_ブリッジON.bat --idle-minutes 0` を実行して
約 2 秒で ON（`request_consumed: true`、`enabled_by: "request_file"`、`idle_seconds_left: null`、Serial 接続・カメラ 60 fps）。
要求ファイルは残らず、ON 中にもう一度 `on` を実行しても消費されるだけで状態は変わらない。`frame` も取得できた。
この機能より前に起動していた PokeCon（PID 20712）では要求が読まれず、`request_consumed: false` と note 付きで返った。
手順 12（PokeCon 未起動で終了コード 2）は単体テストのみで、実機では未確認。

## 入力の経路

入力は画面上のコントローラー（Manual Control → Controller）と同じ
`SoftwareControllerSender` ワーカーで `keys_software_controller` を使って
送ります。`begin_manual_override` を取るので、Commands のパケットが
ブリッジの押下に割り込むことはありません。押下時間はワーカー上で
5 ms 刻みに計測するため、GUI 経由の揺れ（50 ms 周期）が入りません。

- `press`: 押す → 指定 ms 待つ → 離す。終了後に送信前の保持状態へ戻す
- `wait` だけの要求は何も送らず待つだけ（手動優先を取らない。Serial 未接続でも通る）。ブリッジの保持はそのまま残る
- `hold` / `release`: 要求をまたいで保持。`/status` の `held` で確認
- 画面上コントローラーで既に保持中のボタンは土台として維持される
- 入力は操作記録（`_record_software_controller_state`）にも残る

## CLI の使い方

```bash
.venv314\Scripts\python.exe pokecon_ctl.py on
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py list
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py status
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py press A --ms 150
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py seq A:150 wait:500 B:150 LS@90:800 hold:ZL A:100 release:ZL
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py frame --out frame.png --scale 0.5
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py stick L --angle 90 --ms 300 --snap after.png --snap-delay-ms 200
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py frame --out map.png --crop 400,200,480,270
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py start ZA_story
```

### 映像を見ながら操作する（移動量の確認）

ComputerUse のスクリーンショットの代わりに、カメラ映像そのものを取ります。

1. `frame --out before.png --scale 0.5` で操作前の画面を保存する。
2. `stick L --angle 90 --ms 300 --snap after.png --snap-delay-ms 200` のように、
   入力の直後（`--snap-delay-ms` 待ってから）に自動で画面を保存する。
3. 保存した PNG を Claude Code の Read ツールで開いて比較し、次の入力量を決める。
4. 細かい移動量を見るときは `--crop X,Y,W,H`（元映像のピクセル、1280x720 基準）で
   注目範囲だけを切り出し、`--scale 1.0` で等倍にする。

`--snap` は `press` / `stick` / `seq` に付けられる。既定は `--snap-scale 0.5`。
映像は PokeCon が表示しているものと同じフレームで、PokeCon を前面にする必要はない。

```bash
.venv314\Scripts\python.exe pokecon_ctl.py off
```

出力はすべて JSON です。終了コードは 0 成功、1 要求エラー、
2 到達不能（ブリッジ OFF・PokeCon なし・複数候補）。

複数の PokeCon でブリッジが ON のときは `--pid` か `--profile`
（または環境変数 `POKECON_BRIDGE_PID` / `POKECON_BRIDGE_PROFILE`）で選びます。

### コントロール名

- ボタン: `A B X Y L R ZL ZR PLUS MINUS LCLICK RCLICK HOME CAPTURE`
- 十字キー: `UP DOWN LEFT RIGHT UP_LEFT UP_RIGHT DOWN_LEFT DOWN_RIGHT`
- スティック: `LS_UP` などの 8 方向、`LS@90`（角度）、`RS@-45x0.5`（角度と倍率）、
  `LS@(128,0)`（生の X,Y 0..255）。角度は 90 が上、0 が右、-90 が下、180 が左

`seq` のステップ: `A:150`（150 ms 押す）、`A+B:100`（同時）、`UP`（既定 150 ms）、
`wait:500`、`hold:ZL`、`release:ZL`、`neutral`。

## 副画面（2画面目・CompanionPane）を操作する `--pane`

PokeCon の「2画面」ボタンで開く副画面（`SerialController/CompanionPane.py`。独自の
Camera・Serial（Sender）・Commands・ログ欄を持つ、2 台目の Switch 用の画面）も、
同じブリッジから `pane` を指定して操作できます。主画面と副画面は別々の Switch なので、
`--pane 2` を付けた要求は副画面の Serial にだけ届き、主画面には影響しません。

実機確認（2026-11-02 07:20、PokeCon PID 18712、副画面＝Switch_No3 RED JOKER・COM6、主画面 COM9）:
`status` に `panes["2"]`（available・serial_open・camera 60fps・connected）が出る、`--pane 2 status` が
`pane: "2"`・カメラ 1280x720 fresh、`--pane 2 frame` が主画面とは別の RED JOKER のタイトル画面を保存、
`--pane 2 select <v2 の正式名>` が副画面タブで選択、`--pane 2 start` が requested・running、を確認。
その後、副画面で v2 がはじめから実行中（主画面と同時）。`--pane 2 press` 単体、hold 中の OFF 解放、
閉じた後の `no_pane` は未確認。

2026-11-18 追加（実機未確認）: PCゲームパッド・キーボードの送り先（Manual Control「PC操作の送り先・操作記録」）を
`status` の `manual_input_target`（`main` / `companion`）で読める。ブリッジ自身の入力（`press` など）は
これまでどおり `--pane` で決まり、この送り先には影響されない。副画面の Command の `print` は副画面のログ欄に出るので、
`--pane 2 output` で読める（主画面の `output` には出なくなった）。

```bash
.venv314\Scripts\python.exe pokecon_ctl.py --pane 2 status
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py --pane 2 press A --ms 150
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py --pane 2 frame --out sub.png --scale 0.5
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py --pane 2 start SSR3_Story_v2
```

| 項目 | 内容 |
| --- | --- |
| 指定方法 | CLI は全体オプション `--pane`（サブコマンドより前に書く）か環境変数 `POKECON_BRIDGE_PANE`。HTTP は JSON ボディまたはクエリの `pane`。値は `main`（既定。`1` も可）か `2`（`companion` / `secondary` / `sub` も可）。それ以外は `400 bad_pane` |
| 古い PokeCon への安全策 | `--pane` を付けた CLI は最初に `/status` を見て、応答に `pane` が無い（この機能より前に起動した）PokeCon には `409 pane_unsupported` で何も送らない。古い PokeCon に `--pane 2 press A` を送って主画面の Switch を叩いてしまうことはない。再起動すれば使える |
| 対象になるもの | `pane=2` で `/status` `/press` `/hold` `/release` `/neutral` `/stick` `/sequence` `/frame` `/commands` `/command/select` `/command/start` `/command/stop` `/command/reload` `/output` が副画面の Serial・Camera・Commands・ログ欄に向く。`/controls` と `/disable` は pane に関係なくブリッジ全体 |
| 副画面が無いとき | 「2画面」を開いていない、または「閉じる」の途中のときは `409 no_pane`。pane を付けない `/status` の `panes["2"]` が `available: false` と理由（`not_open` / `closing`）を返す |
| 送信経路 | 副画面には画面上コントローラーのワーカーが無いので、ブリッジが自前の `KeyPress(pane.sender, priority=True)` と専用ワーカースレッド（`ExternalControlBridgeCompanion`）で送る。副画面の Sender の `begin_manual_override` を取るので、副画面の Commands のパケットがブリッジの押下に割り込まない。主画面の操作記録（`_record_software_controller_state`）には残らない |
| 保護 | 主画面と同じ意味で副画面にも適用する。副画面の Command 実行中の入力は `409 command_running`（`--pause-command` を明示したときだけ `request_pause` → 入力 → `resume`）、副画面の Serial 未接続は `409 serial_closed`、押下時間・HOME・連打・ステップ数・合計時間の上限、OFF 時の保持解放、無操作で自動 OFF。主画面の Command が動いていても副画面には入力でき、その逆も同じ |
| 保持 | `hold` / `release` / `neutral` は pane ごとに独立。`/status` の `held` は指定した pane の保持、`panes[<pane>].held` に両方が出る。OFF 時は、Command の実行中でも両方を離す。押したままの間、マイコンの Command は開始できない（`start` は `requested: true` を返すが始まらず、理由が Output に出る。2026-12-24） |
| Commands | `--pane 2 commands` は副画面のコンボボックス（主画面と同じ読み込み済み一覧）と選択中・実行中・接続状態・InputSet 名。`select` / `start` / `stop` は副画面の Start / Stop ボタンと同じ。`start` は副画面が接続済み（映像と Serial）で Command 未実行のときだけ通り、接続中・録画保存中は `409 pane_busy`、未接続は `409 serial_closed`、実行中は `409 not_idle`。`start` は主画面と同じく `requested: true` で即時に返り、副画面の Start は GUI キューで実行される。2026-11-02 から副画面の Start も主画面と同じ開始確認フック（Command の `prompt_start_preview`。SSR3 v2 の「確認して実行」）を通すので、ダイアログが出たら `dialogs` / `dialog-answer` で答える（確認なしで Command に入らない）。実行中かは `--pane 2 commands` の `running`、失敗の文面は `pane-state` の `status_text`。`reload` は 2026-11-03 から画面ごと（`--pane 2 reload` は副画面だけ、pane なし／`--pane main` は主画面だけ。もう片方は実行中のままでよい。下の「画面ごとの Commands 再読込」）。2026-11-03 より前に起動した PokeCon では `--pane 2 reload` が主画面を再読込してしまうので、CLI が `409 pane_reload_unsupported` で何も送らない |
| Output | `--pane 2 output` は副画面のログ欄（直近 100 行まで保持）。`--panel` は無視する |
| `list` | 生きているブリッジごとに `/status` を 1 回問い合わせ、`panes`（使える pane と Serial / 接続 / Command / カメラ FPS）を付ける。問い合わせに失敗した PokeCon は `panes: null`。pane を知らない古い PokeCon は `main` だけ |

### 副画面の実機確認手順（2026-11-02 追加。1〜3・5 と `select` / `start` は実機確認済み、4・6〜8 は未確認）

ソース変更は起動済みの PokeCon に反映されないので、副画面を開いた PokeCon を再起動してから確認する。

1. PokeCon を再起動し、「2画面」で副画面を開いて Switch_No3 の InputSet（RED JOKER）を接続する。
2. `PokeCon_ブリッジON.bat` か GUI でブリッジを ON にし、`pokecon_ctl.py status` の `panes["2"]` が
   `available: true`・`connected: true`・`serial_open: true` になることを確認する。
3. `pokecon_ctl.py --pane 2 status` が `"pane": "2"` と副画面のカメラ FPS・取得解像度を返すことを確認する。
4. `pokecon_ctl.py --pane 2 press A --ms 150` で Switch_No3 にだけ A が届き、主画面（BLACK ACE）には
   何も起きないことを確認する。逆に `pokecon_ctl.py press A` は主画面にだけ届くことを確認する。
5. `pokecon_ctl.py --pane 2 frame --out sub.png --scale 0.5` が副画面の映像（主画面とは別の画面）を保存することを確認する。
6. 副画面で Commands を Start し、`--pane 2 press A` が `command_running` で拒否されること、
   `--pause-command` 付きで入ったあと副画面の Command が再開すること、その間も主画面の `press A` は通ることを確認する。
7. `--pane 2 hold ZL` 中にブリッジを OFF（`off` またはチェック解除）にすると Switch_No3 で ZL が離れることを確認する。
8. 副画面を「閉じる」で閉じたあと `--pane 2 status` が `no_pane`（終了コード 1）になり、
   `status` の `panes["2"]` が `available: false` になることを確認する。

## ポップアップ（ダイアログ）を一覧・応答する `dialogs` / `dialog-answer`

PokeCon が出すポップアップ（確認・警告・エラーのメッセージボックス、入力ダイアログ）を
ComputerUse で押す代わりに、ブリッジから一覧して、ボタンを名前で押せます。
`--pane` とは無関係で、この PokeCon プロセスが出しているものだけが対象です。

実機確認（2026-11-02 09:48、PokeCon PID 18712）: 主画面の Commands 停止後に出たネイティブのダイアログ
「Commands録画の保存」（`#32770`、はい／いいえ）が `dialogs` に出て、
`dialog-answer --button yes --title Commands録画の保存` で閉じた（`method: wm_command`、`closed: true`、
Output#2 に「[Claude Codeブリッジ] ダイアログ…の「はい」を押しました」）。その後、録画の結合
（開始ボタンが「Finalizing recording...」）が終わるまでの約 1 分は Tk スレッドが塞がり、`commands` が
`gui_timeout`、`dialogs` が `tk_error: gui_timeout`（ネイティブの一覧は出る）になり、Reload は受け付けられても
実行されなかった（結合後に戻る）。Tk ダイアログの一覧・応答、起動直後のポップアップ中の ON は未確認。

```bash
.venv314\Scripts\python.exe pokecon_ctl.py dialogs
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py dialog-answer --button OK
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py dialog-answer --button いいえ --title 録画保存処理中
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py dialog-answer --button yes --id win:0x1234
```

| 項目 | 内容 |
| --- | --- |
| 対象の 2 種類 | (1) tkinter の `Toplevel` ダイアログ（`simpledialog`、PokeCon 独自の確認ダイアログ）。Tk スレッドで Label / Message の文面と Button の文字を集め、`widget.invoke()` で押す。(2) ネイティブの `#32770` ダイアログ（`tkinter.messagebox` / `filedialog` は Windows ではネイティブ）。`EnumWindows` でこのプロセス（PID）の窓だけを集め、Static の文面と Button の文字・コントロール ID を読み、ダイアログへ `WM_COMMAND`（`BN_CLICKED`）を Post して押す（閉じなければ `BM_CLICK` で再試行） |
| 触らないもの | マウス・キーボード・前面ウィンドウには一切触れない。他プロセスの窓（`PokeConUpdateChecker.py` の「更新確認」、`PokeCon_固まり復旧.bat` の復旧画面、別の PokeCon）は一覧にも出ないし押せない（`403 foreign_window`） |
| 一覧（`GET /dialogs`） | `dialogs[]` の各要素: `id`（`win:0x<HWND>` または `tk:<Tk パス>`）、`kind`（`native` / `tk`）、`title`、`text[]`、`buttons[]`（`text`＝アクセラレーター `(&Y)` を除いた表示名、`name`＝ロケールに依らない名前 `ok` `cancel` `yes` `no` `retry` `abort` `ignore` `close` `continue`、`ctrl_id`、`enabled`）、`visible`、Tk は `modal`（grab 中か）。ほかに `tk_error`（`no_root` / `gui_timeout`：Tk 側を列挙できなかった理由。ネイティブの一覧は出る）、`gui_pump`（ブリッジ専用の Tk ポンプが動いているか）。`--include-hidden` で非表示の窓も含める |
| 応答（`POST /dialog/answer`） | `button` は必須。`name`（`OK` / `yes` / `no` / `cancel` …大文字小文字無視）、表示名（`はい` `いいえ` `それでも反映` …）、コントロール ID（`6`）、ボタン id のどれでも可。ダイアログが 1 つならそれに押す。複数あるときは `--id`（`dialogs` の `id`）か `--title`（題名の部分一致）で選ぶ。該当が複数なら `409 ambiguous_dialog`、無ければ `404 no_dialog`、そのボタンが無ければ `404 no_button`、無効化されていれば `409 button_disabled` |
| 結果 | `{"dialog": {...}, "button": {...}, "method": "invoke" / "wm_command" / "bm_click", "closed": true/false, "recorded": true}`。`closed` が false ならダイアログはまだ開いている（もう一度 `dialogs` で確認） |
| 記録 | 押すたびに Output#2（Analysis）へ「[Claude Codeブリッジ] ダイアログ「確認」の「はい」を押しました（native, wm_command, 閉じた）」の 1 行を書き、ログにも残す |
| ブリッジ ON 前のポップアップ | ブリッジ本体・ON 要求ファイルの監視（2 秒ごと）・ブリッジ専用の Tk ポンプ（100 ms ごと）は、2026-11-02 から `PokeControllerApp.__init__` の先頭（ウィジェット生成の前）で始まる。Tk は `wait_window`（Tk のダイアログ）の中でも、`tk_messageBox`（`TCL_SERVICE_ALL` で `MessageBoxW` を呼ぶ）の中でも `after` タイマーを回すので、起動直後のポップアップが `__init__` を止めていても `PokeCon_ブリッジON.bat` は通り、`dialogs` / `dialog-answer` が使える。`TCL_SERVICE_ALL` 中にネイティブのモーダルループで `after` が回ることは単体テスト `TclServiceModeTests` で再現している。`__init__` より前（`Window.py` の `main` が出す plyer 未インストールの「Warning」）だけは対象外 |
| 既知の制約 | 一覧の `text` は Label / Static の文字だけ（Entry の中身や Text ウィジェットは出ない）。`simpledialog.askstring` のような入力ダイアログは `cancel` で閉じるか、GUI で入力する。Tk の一覧は Tk スレッドの応答（2 秒）が必要で、応答が無いときは `tk_error: gui_timeout` を返しつつネイティブの一覧だけ出す。録画の結合（Finalizing recording...）中は Tk スレッドが塞がるので、`commands` / `reload` などの GUI 経由の要求は `gui_timeout` になり、Reload は受け付けられても結合が終わるまで実行されない（実機で約 1 分） |

### Commands タブに埋め込まれた「開始画面の確認」 `start-preview`

SSR3 v2 を「はじめから」Start すると、PokeCon は確認を Commands タブの中（`CommandQuickRun.show_start_preview` の
`ttk.LabelFrame`「開始画面の確認」）に埋め込んで表示します。これは Toplevel ではないので従来の「ダイアログ」では
ありませんが、`dialogs` にも `kind: embedded` で出て、`start-preview` で状態取得・キャンセル・確認ができます。
確認が保留のあいだ `Window.startPlay` は何もせずに戻るため、`start` は `409 start_preview_pending` を返します。

```bash
.venv314\Scripts\python.exe pokecon_ctl.py start-preview
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py start-preview --confirm
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py start-preview --cancel
```

| 項目 | 内容 |
| --- | --- |
| 状態（`GET /start-preview`） | `pending`（`_command_start_preview_pending`）、`run_dialog_pending`（Step 実行設定の `_command_run_dialog` が開いている）、`previews[]`（埋め込みの「開始画面の確認」＝`kind: embedded` と、v2 のダイアログ版 `StartPreviewDialog`（Toplevel「SSR3 Story v2 — はじめからの開始画面」）＝`kind: tk`。各要素に `text[]`、`buttons[]`、`cancel` / `confirm`（`text`・`enabled`・`id`））、`count`、`tk_error`。`status` にも `start_preview: {pending, run_dialog_pending}` が出る（Tk を触らない素の値） |
| 確認（`--confirm`） | 「確認して実行」（画像が読めなかったときは「画像なしで実行」）を押す＝GUI の accept() と同じ。画像の読み込み中・再確認中で無効なら `409 button_disabled`（少し待って再実行）。主画面の再起動が録画の保存を待っている間は、押しても始まらないので `409 restart_pending`。押したあと PokeCon 側が開始設定を再確認し、通れば Command が始まる（`commands` の `running` で確認） |
| キャンセル（`--cancel`） | 「キャンセル」を押す＝GUI の finish() と同じ。確認が消え、Start はしない |
| 複数あるとき | 埋め込みとダイアログ版が同時に出ている場合は `--id`（`start-preview` の `id`）で選ぶ。無ければ `409 ambiguous_dialog`。保留が無ければ `404 no_start_preview` |
| `start` の返り値 | 確認が保留中は `409 start_preview_pending`、Step 実行設定ダイアログが開いていれば `409 run_dialog_pending`（これは Toplevel なので `dialogs` / `dialog-answer` で答える）。ブリッジの `restart` で出した再起動の確認に答える前（副画面の `start` も）と、再起動が録画の保存を待っている間は `409 restart_pending`、Commands のデバッグ画面が調整入力・再試験・「はじめから」の準備をしている間は `409 not_idle`（どれも、Start が何もしないか、答えた後に遅れて始まる状態。2026-12-24 追加） |
| 副画面 | 副画面の Start は `_pokecon_embedded_start_preview` を設定しないので、v2 はダイアログ版（Toplevel）を出す。`dialogs` / `dialog-answer --button 確認して実行`（または `キャンセル`）で答える。`start-preview` の `previews` にも `kind: tk` で出る |
| 記録 | 押した内容は Output#2 に「[Claude Codeブリッジ] ダイアログ「開始画面の確認」の「キャンセル」を押しました」のように残る |

### Start / Reload を止める Step 実行設定ダイアログ `run-dialog`

`Window.startPlay` と `Window.reloadCommands` は、Step 実行設定ダイアログ（`_command_run_dialog`、
`_prompt_command_run_settings` が `@single_command_run_dialog` で保持する）が残っている間は
`activate()` して何もせずに戻ります。ダイアログは `attach()` 直後は withdrawn（非表示）なので、
通常の `dialogs` には出ません（`dialogs --include-hidden` には出る）。`run-dialog` はこれを専用に扱います。

```bash
.venv314\Scripts\python.exe pokecon_ctl.py run-dialog
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py run-dialog --cancel
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py run-dialog --confirm
```

| 項目 | 内容 |
| --- | --- |
| 対象（`source`） | `step_settings`＝`_command_run_dialog` に付いた Toplevel「〈Command〉 - Step実行設定」（withdrawn でも一覧に出る。ボタン: キャンセル／Commands既定で開始／この設定で開始）、`quick_run_dialog`＝Commands タブの「開始位置・その他の操作」をダイアログ配置にしたときの Toplevel「Commands - 開始位置・その他の操作」（開始をやめる／この内容で開始。表示中のみ、`--include-hidden` で非表示も）、`quick_run_confirmation`＝同パネル内の埋め込み確認（内容を確認して実行／キャンセル。表示中のみ） |
| 状態（`GET /run-dialog`） | `pending`（`_command_run_dialog` が残っているか）、`start_preview_pending`、`commands_loaded`、`dialogs[]`（各 `source` / `title` / `text` / `buttons` / `visible` と `cancel` / `confirm` のボタン）、`count`、`tk_error`。`pending` なのに `dialogs` が空なら Start が `_prompt_command_run_settings` の内側（入れ子のポップアップなど）で止まっている（`note` に説明。`dialogs --include-hidden` で探す） |
| `--cancel` | 「キャンセル」／「開始をやめる」を押す。無ければ Toplevel の × と同じ `WM_DELETE_WINDOW` を実行する（`method: wm_delete_window`）。2026-11-10 から `quick_run_dialog` は窓自身の「開始をやめる」、`quick_run_confirmation` は「キャンセル」を押す（それまでは開始位置ダイアログの中にある非表示の埋め込み確認の「キャンセル」を押してしまい、ダイアログが閉じなかった） |
| `--confirm` | 「この設定で開始」／「この内容で開始」／「Commands既定で開始」／「内容を確認して実行」を押す（無効なら `409 button_disabled`）。`quick_run_dialog` は「この内容で開始」、`quick_run_confirmation` は「内容を確認して実行」だけ。押しても始まらない時は、`start` と同じ `409 restart_pending` / `409 not_idle` で断る（2026-12-24） |
| `--activate` | `_command_run_dialog.activate()`（GUI で Start を押したときと同じ、隠れたダイアログを前に出す）。ユーザーが GUI で続けたいとき用 |
| `start` / `reload` の返り値 | `_command_run_dialog` が残っていれば `409 run_dialog_pending`（`reloadCommands` も `startPlay` も黙って戻る状態）。Commands 読み込み中の `reload` は `409 commands_loading`。開始画面の確認が保留なら `start` も `reload` も `409 start_preview_pending`（`reload` は確認中の Command を差し替えてしまうため先に `start-preview` で答える）。2026-11-02 12:15〜13:10 に `reload` が `requested: true` のまま一度も効かなかった原因がこの保留で、以後は必ずエラーで分かる |
| 複数あるとき | `--id`（`run-dialog` の `id`）で選ぶ。無ければ `409 ambiguous_dialog`。何も無ければ `404 no_run_dialog` |

### 開始 Step とデバッグ項目を指定して開始する `run-dialog --step` / `start --step`（2026-11-10 追加・実機未確認）

開始位置ダイアログの「開始」（Step）とデバッグ項目（ZA_story の `COMMAND_DEBUG_OPTIONS`: ResetDebug / BATTLE_DEBUG /
Debug_A_Check / ZA_SUPPLEMENTAL / BEEDLE_ROUTE / fastread / TESTADDCODE / testcode）を CLI から選べる。人が GUI で
Step を選ぶ必要はない。選択は Tk スレッドでウィジェットの変数を設定するだけで、マウス・キーボード・前面ウィンドウには触れない。
**開始ボタンは `--confirm` を付けたときだけ押す。** 候補に無い Step 名・デバッグ名は、何も変えず・何も押さずにエラーで返る。

ZA_story を主画面で 3_STORY_CANARI_28 から、ResetDebug・BATTLE_DEBUG・Debug_A_Check を ON で開始（1 回で Start →
開始位置ダイアログで選択 →「この内容で開始」）:

```bash
.venv314\Scripts\python.exe pokecon_ctl.py start ZA_story --step 3_STORY_CANARI_28 --debug ResetDebug=1 --debug BATTLE_DEBUG=1 --debug Debug_A_Check=1 --confirm
```

`--confirm` を外すと、Start で開いたダイアログに選択を入れたところで止まる（返り値で確認してから `run-dialog --confirm`）:

```bash
.venv314\Scripts\python.exe pokecon_ctl.py start ZA_story --step 3_STORY_CANARI_28 --debug ResetDebug=1 --debug BATTLE_DEBUG=1 --debug Debug_A_Check=1
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py run-dialog --confirm
```

すでに開いているダイアログで選び直す（指定しない項目はそのまま）・候補を調べる:

```bash
.venv314\Scripts\python.exe pokecon_ctl.py run-dialog --step 3_STORY_CANARI_28 --debug BATTLE_DEBUG=0
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py run-dialog --list-steps --filter CANARI_2
```

副画面（開始ダイアログが無いので、Start がその場で適用する）:

```bash
.venv314\Scripts\python.exe pokecon_ctl.py --pane 2 start ZA_story --step 3_STORY_CANARI_28 --debug ResetDebug=1 --confirm
```

| 項目 | 内容 |
| --- | --- |
| `--step NAME` | Step の状態名（`3_STORY_CANARI_28`）、id（`state:STATE_3_STORY_FUNCTION:3_STORY_CANARI_28`）、ラベル、画面の表示文字のどれか。完全一致、無ければ大文字小文字を無視して一致。開始位置パネル（`quick_run_*`）は `current` / `first` / `default`（現在の Step／先頭から／Commands既定）も可。Step を選ぶとパネルのタブは「ストーリー」に戻る（おくりものループのタブから外れる） |
| `--debug NAME=1\|0` | 繰り返し指定（`--debug A=1,B=0` も可）。値は 1/0・on/off・true/false・yes/no。名前は大文字小文字を無視して一致。**指定しない項目は今の値のまま**（主画面はダイアログに表示中のチェック状態＝InputSet 保存値／既定値、副画面は Command 自身の初期値） |
| 対象 | `run-dialog --step` は開いているもの: `step_settings`（Window の Step実行設定）、`quick_run_dialog`（開始位置ダイアログ）、`quick_run_confirmation`（埋め込み確認。選択は同じパネル）。どれも無く、開始位置パネルを「Commandsタブに表示」にしているときは、そのパネル（`source: quick_run_panel`）を選ぶ。ダイアログ配置で閉じているときは `404 no_run_dialog`（`start --step` を使う） |
| `start --step` の流れ | 先に Command のソースの候補で Step・デバッグ名を確かめる（ここで不正なら Start も押さない）。(1) 開始位置パネルがダイアログ配置: パネルに選択を入れてから Start →ダイアログが出るのを待ち（`--wait` 既定 10 秒）→ダイアログで選択を確かめる→`--confirm` なら「この内容で開始」。(2) Commandsタブ表示: パネルに選択を入れ、`--confirm` のときだけ Start（無ければ Start は押さない）。(3) パネルが無い構成: Start → Step実行設定が出るのを待って選択→`--confirm` なら「この設定で開始」。Start の手前の拒否（`run_dialog_pending` / `start_preview_pending` / `restart_confirmation` / `restart_pending` / `not_idle`）は通常の `start` と同じ。再起動直後は `--confirm-restart` も付ける |
| `--confirm` | 選択のあと開始ボタン（「この内容で開始」／「この設定で開始」／Commandsタブ表示なら Start）を押す。`start --confirm` だけ（`--step` なし）は、ダイアログの今の内容で開始 |
| 返り値 | `source`、`command`、`start`（`name` / `id` / `label` / `variable` / `value` / `description` / `display`。Commands既定などで Step が無いときは `null` と `choice`）、`debug`（**全デバッグ項目の選択後のチェック状態** `{"ResetDebug": true, "BATTLE_DEBUG": true, "Debug_A_Check": true, ...}`）、`changed`（`start`: 開始が変わったか、`debug`: 値が変わった項目）、`status_text`（パネルの「開始: …」やダイアログの説明）、`tab`、`dialog`（`id` / `title` / `visible`）、`confirm_button`（`text` / `enabled`）、`start_pressed`（Commands の Start を押したか。ダイアログ配置ではダイアログを開くために押す）、`confirmed`（開始ボタンを押したか）、押したときは `pressed`（`button` / `method` / `closed`）、`recorded`、`flags`。Commandsタブ表示で押さなかったときは `note` |
| 副画面（`--pane 2`） | 副画面には開始ダイアログが無い。`--confirm` なしは選択の確認だけ（`requested: false`、Start は押さない）。`--confirm` で `CompanionPane.start_run_config` に入れて副画面の Start を押し、Start が Command を作った直後（開始画面の確認より前）に `apply_command_run_options` で適用する（その 1 回だけ。断られた Start では捨てる）。返り値の `debug` は指定した項目＋未指定は `COMMAND_DEBUG_OPTIONS` の既定、`debug_specified`。副画面のログ欄と状態に「開始: … / デバッグ: …」が出る。`run-dialog --pane 2 --step` は `404 no_run_dialog` |
| `--list-steps` | `GET /run-dialog/steps`。開いているダイアログ（無ければ開始位置パネル、パネルが別の Command を表示中ならソース）の候補 `steps[]`（`name` / `id` / `label` / `variable` / `description`）と `debug_options[]`（`attribute` / `label` / `default` / 今の `value`）、`total` / `matched` / `truncated`、`current`。`--filter`（部分一致）、`--limit`（既定 100）、`--name`（別の Command のソース）。ZA_story は 1167 件 |
| エラー | `404 step_not_found`（`near`: 近い名前、`candidates_total`）、`409 ambiguous_step`（`candidates`: id。id で指定し直す）、`404 unknown_debug_option`（`unknown` / `available`）、`400 bad_debug`、`400 unsupported_step`（Step実行設定や副画面で `current` など）、`409 no_run_settings`（パネルが無く、その Command に開始位置が無い＝Start するとダイアログ無しで始まるので押さない）、`409 run_dialog_not_ready`（Step実行設定に選択用の情報が無い）、`504 run_dialog_timeout`（Start は押したがダイアログが出ない。`start_pressed: true`）、`409 preview_pending` / `started_without_dialog`（Start が別の確認へ進んだ／ダイアログ無しで始まった）、`409 button_disabled` / `ambiguous_dialog` / `no_run_dialog`。CLI は 2026-11-10 より前に起動した PokeCon（`GET /run-dialog` に `step_selection` が無い）には `409 selection_unsupported` で何も送らない（古い PokeCon は `--step` を無視して Start だけ押すため） |
| 記録 | Output#2（Analysis）とログに「[Claude Codeブリッジ] 開始位置（quick_run_dialog）: ZA_story 開始「3_STORY_CANARI_28」 デバッグ ResetDebug=1 BATTLE_DEBUG=1 Debug_A_Check=1 … → 「この内容で開始」を押しました（閉じた）」の 1 行 |
| 仕組み | `SerialController/ExternalControlRunSelection.py`（照合・検証・パネル／ダイアログの読み書き）。開始位置パネルは `CommandQuickRun` の `choice` / `debug_vars` / `refresh_choices()`、Step実行設定は `Window._prompt_command_run_settings` が `present()` の直前に `_command_run_dialog.controls`（`start` / `debug` / `display` / `mapping` / `refresh`）を付ける。ZA_story.py・CommandQuickRun.py は変更していない |

#### 開始 Step 指定の実機確認手順（PokeCon の再起動後）

1. `run-dialog` の返り値に `"step_selection": true` が出ることを確認する（出なければ再起動前の PokeCon）。
2. `run-dialog --list-steps --filter CANARI_28` で `3_STORY_CANARI_28` が 1 件出て、`debug_options` に ResetDebug /
   BATTLE_DEBUG / Debug_A_Check と今のチェック状態が出ることを確認する。
3. `start ZA_story --step 3_STORY_CANARI_29x` が `404 step_not_found`（`near` に候補）で、Start もダイアログも出ないことを確認する。
4. `--confirm` なしの `start ZA_story --step 3_STORY_CANARI_28 --debug ResetDebug=1 --debug BATTLE_DEBUG=1 --debug Debug_A_Check=1`
   で開始位置ダイアログが開き、「開始」欄が 3_STORY_CANARI_28、3 つのチェックが ON になっていること（GUI の見た目と返り値の
   `debug` が一致）、Command は始まっていないことを確認する。
5. `run-dialog --step 3_STORY_CANARI_28 --debug BATTLE_DEBUG=0` で BATTLE_DEBUG だけが外れ、他は残ることを確認する（必要なら戻す）。
6. `run-dialog --confirm`（または最初から `start ... --confirm`）で開始し、Output / ログで ZA_story が 3_STORY_CANARI_28 から
   ResetDebug・BATTLE_DEBUG・Debug_A_Check 有効で動き出すことを確認する。
7. `run-dialog --cancel` で開始位置ダイアログが「開始をやめる」で閉じる（`closed: true`）ことを確認する。
8. 副画面を使う場合だけ: `--pane 2 start <Command> --step ...`（`--confirm` なし）が `requested: false` で Start しないこと。

### 開始の画面の別タブ・副画面の「実行内容」を選んで開始する `start --mode`（2026-12-06 F134 追加・実機未確認）

Command が `COMMAND_RUN_MODES`（開始の画面の別タブ）を持つとき、Step の代わりにタブを選んで開始する。画面クリック（ComputerUse）は要らない
（ユーザー 2026-12-06「そもそもブリッジ登録でcomputerUSe不要とすべき」）。例は SSR3_Story_v3 のトレード（送信側 `trade_send`・受け取り側 `trade_receive`）。

```powershell
.venv314\Scripts\python.exe pokecon_ctl.py start "SSR3_Story_v3 (SSR/SSR3_Story_v3/Command/SSR_Story)" --mode trade_send --confirm
.venv314\Scripts\python.exe pokecon_ctl.py run-dialog --confirm --id <返り値の tab_start.id>
.venv314\Scripts\python.exe pokecon_ctl.py --pane 2 start "SSR3_Story_v3 (SSR/SSR3_Story_v3/Command/SSR_Story)" --mode trade_receive --confirm
```

| 項目 | 内容 |
|---|---|
| `--mode KEY` | タブの key（`trade_send`）か、そのラベル（`トレード（送信側）`）。key は大文字小文字を無視して一致。`story`（または `ストーリー`）はパネルの最初の「ストーリー」タブ。タブは Command の既定から始まる（GUI のタブにも開始位置・デバッグの欄が無い）ので、`--step` / `--debug` とは一緒に使えない（CLI は送らずに止める。ブリッジは `400 mode_with_step`）。空白だけの `--mode` は `400 bad_mode`（今のタブで Start しないため） |
| 選んだタブは残る | GUI でタブを押したときと同じく、`--mode` で選んだタブは次に替えるまで残る。その後の `start NAME --confirm`・`--debug` だけの start・ブリッジを通さない Start も、そのタブで動く（返り値の `run_mode` / `tab` に出る）。ストーリーへ戻すのは `start NAME --mode story`（`--confirm` 無しなら戻すだけ）か `--step`（Step を選ぶとストーリーのタブに戻る） |
| `run-dialog --mode` | 開いている開始の画面（無ければ「Commandsタブに表示」のパネル）のタブを選ぶ。`--confirm` で開始ボタンを押し、`start --mode` と同じく `tab_start` を返す。タブの確認がすでに出ているとき（`source: quick_run_confirmation`）は、それに答えずにタブを替えないよう `409 tab_confirmation_pending`（先に `run-dialog --confirm --id` か `--cancel --id`） |
| タブの中の設定 | タブの中の項目（トレードは使うデータ・版・Switch のユーザー）はブリッジからは選ばない。トレードは `Command/Extended/トレード/trade_settings.json` に書いてあり、主画面のタブは **Command を選んだとき（タブを作るとき）にだけ** このファイルを読み、Start のたびに画面の値をファイルへ書き戻す。ファイルを手で直したら、別の Command を `select` してから `select SSR3_Story_v3` で選び直す（または PokeCon の再起動）。選び直さずに Start すると古い値で上書きされる。副画面の「実行内容」（ブリッジからの開始）は開始のたびにファイルを読む。副画面の GUI の Start の画面は「実行内容」で役を選ぶと主画面のタブと同じ欄が出る（開くたびにファイルから作る・2026-12-07 F136） |
| 主画面の流れ | 先に Command のクラスの `COMMAND_RUN_MODES` でキーを確かめる（ここで不正なら Command の選択も Start もしない）。開始位置パネルのタブをそのキーにして（`mode` と `show_mode()`。GUI でタブを押したのと同じ）、Commandsタブ表示なら Start、ダイアログ配置なら Start →ダイアログで「この内容で開始」。`--confirm` が無ければタブを選ぶだけで押さない（通常の `--step` と同じ） |
| タブの確認 | タブが開始前に確認を出すとき（`prepare_start` の文面。トレードはセーブの上書きの確認）、`--confirm` でも**押さない**。返り値の `tab_start` が `state: "confirmation"` で、`text`（文面）・`id`・`confirm`（「内容を確認して実行」）を返す。文面を読んでから `run-dialog --confirm --id <id>` で押すと、その場で開始する。確認の無いタブは `tab_start.state: "started"`。`--wait` 秒（既定 10）たっても始まらず確認も出ないときは `state: "waiting"` と開始位置パネルの状態の文（`status_text`）。CLI は `--mode --confirm` のときだけ待ちを 2 回分とる |
| 副画面（`--pane 2`） | 「実行内容」に出るもの（`COMMAND_RUN_MODES` の `"companion": True`）だけ選べる。`--confirm` で `CompanionPane.start_run_config` に `run_mode` を入れて副画面の Start を押し、Command を作った直後に `apply_command_run_mode(KEY, {})`（GUI の「実行内容」と同じ入口）。`--confirm` なしは確認だけ（`requested: false`）。返り値の `run_mode` / `tab`、副画面のログに「実行内容=KEY」 |
| エラー | `404 command_not_found`（名前は `commands` の一覧どおり。PokeCon は NAME に読み込んだフォルダーを足すので `SSR3_Story_v3` だけでは見つからない）、`404 unknown_mode`（`available`: 選べるタブの key とラベル）、`409 no_run_modes`（その Command にタブが無い）、`409 mode_not_shown`（キーは Command にあるがパネルがそのタブを作れなかった。タブの builder の失敗、または Command を選んだ後にタブが増えた。パネルの状態の文を見る。このときだけ Command の選択は済んでいる）、`409 no_mode_tabs`（パネルの無い構成＝Step実行設定にはタブが無い）、`400 mode_with_step` / `bad_mode`、`409 tab_confirmation_pending`。どれも Start・開始ボタンを押さない。CLI は `GET /run-dialog` に `run_mode_selection` が無い PokeCon（2026-12-06 より前に起動）には `409 run_mode_unsupported` で何も送らない（古い PokeCon は `mode` を無視してストーリーのタブで開始するため） |
| 記録 | Output#2（Analysis）の「開始位置（…）」の 1 行に「タブ「トレード（送信側）」」が付く |
| 仕組み | `ExternalControlRunSelection.run_modes`（`CommandQuickRun.refresh_modes`・`CompanionPane.companion_run_modes` と同じ読み方）・`match_run_mode`、`_Target.plan(step, debug, mode)`、ブリッジの `_gui_start_select_begin` / `_await_tab_start` / `_companion_start`。CommandQuickRun.py・CompanionPane.py は変更していない |

#### タブ指定の実機確認手順（PokeCon の再起動後）

1. `run-dialog` の返り値に `"run_mode_selection": true` が出ることを確認する。
2. `start "SSR3_Story_v3 (SSR/SSR3_Story_v3/Command/SSR_Story)" --mode nope --confirm` が `404 unknown_mode`（`available` に trade_send / trade_receive）で、何も押されないことを確認する。
3. `start "SSR3_Story_v3 (SSR/SSR3_Story_v3/Command/SSR_Story)" --mode trade_send --confirm` で開始の画面が送信側のタブになり、`tab_start.state: "confirmation"` と上書きの確認の文面が返ることを確認する（Command はまだ始まっていない）。
4. `run-dialog --confirm --id <tab_start.id>` で送信側のトレードが始まることを確認する。
5. 副画面: `--pane 2 start "SSR3_Story_v3 (SSR/SSR3_Story_v3/Command/SSR_Story)" --mode trade_receive --confirm` で受け取り側が始まり、副画面のログに「実行内容=trade_receive」が出ることを確認する。
6. 主画面が止まってから `start "SSR3_Story_v3 (SSR/SSR3_Story_v3/Command/SSR_Story)" --mode story`（`--confirm` 無し）で、開始の画面のタブがストーリーに戻ることを確認する。

### PokeCon が出しうるポップアップ（Window.py の静的な一覧・実機の文面は未確認）

| 場面 | 題名 | 文面（要約） | ボタン | 種類 |
| --- | --- | --- | --- | --- |
| 起動時（カメラを開く `apply_video_source`） | Video input | 選択したCamera Nameの映像を開けませんでした。別のPokeConで使用中でないか、USB接続を確認してください。／入力するゲームウィンドウを選択してください。／ウィンドウ映像入力を開始できません。 | OK | native |
| 起動時（カメラ／Serial／音声が別の PokeCon と重複、`_confirm_shared_device`） | CameraはほかのPokeConで使用中（Serial／Audio も同様） | ほかのPokeConで使用中です: 〈InputSet / PID〉 同じ機器をこのPokeConにも反映しますか？ | それでも反映／反映しない | tk |
| 起動時（InputSet の復元 `_apply_input_set_data` / `_apply_serial_input_set`） | InputSet | 登録したカメラ／音声デバイス／ゲームウィンドウを検出できませんでした。／登録したSerial Deviceを一意に検出できませんでした。 | OK | native |
| 起動時（`__init__` より前、`main`） | Warning | "plyer" is not installed. … | OK | native（ブリッジ対象外） |
| いつでも（Tk コールバックの例外） | PokeCon 処理エラー | 画面処理でエラーが発生しました。PokeConは終了せず継続します。 | OK | native |
| 「2画面」を開くとき | （なし） | `CompanionPane` はポップアップを出さない | — | — |
| 副画面の接続 | （なし） | 失敗は副画面の状態ラベル（「副画面のカメラは他の画面で使用中です。」など）に出る。`--pane 2 status` の `connected` / `serial_open` で確認 | — | — |
| 終了時（× / `exit`） | 確認 | Poke Controllerを終了しますか？ 録画中のAVI/WAVを安全に閉じた後、PokeCon本体を終了し、別画面でMP4をまとめて作成します。 | はい／いいえ | native |
| 終了時（録画の後処理中） | 録画保存処理中 | MP4作成またはCommands録画の結合中です。保存終了後にPoke Controllerを閉じますか？ | はい／いいえ | native |
| 終了時（`_exit_now`） | 確認 | Poke Controllerを終了しますか？ | はい／いいえ | native |
| Commands Start（`_prompt_command_run_settings` など） | Commands Step実行設定／Step実行設定 | 開始位置候補を取得できない…／開始場所を選択してください。 | OK | native（Step 実行の選択画面は tk） |
| Commands Stop（監視録画） | Commands録画の保存 | 今回のCommands録画を保存しますか？ など | はい／いいえ／OK | native（2026-11-02 09:48 に一覧と「はい」を実機確認） |
| Recording | Recording | カメラ映像を開始してから録画してください。 など | OK | native |

### ポップアップの実機確認手順（2026-11-02 追加。3・4 のネイティブ分は「Commands録画の保存」で実機確認済み、他は未確認）

1. 副画面を開いた PokeCon を再起動する（変更は再起動後にしか効かない）。起動直後にポップアップが出ている場合はそのまま 2 へ。
2. ポップアップが出たまま `PokeCon_ブリッジON.bat` を実行し、数秒で ON になること（`request_consumed: true`）を確認する。
3. `pokecon_ctl.py dialogs` にそのポップアップが `kind` / `title` / `text` / `buttons` 付きで出ることを確認する（起動直後のカメラ／InputSet の警告は `native`、「…はほかのPokeConで使用中」は `tk`）。
4. `pokecon_ctl.py dialog-answer --button OK`（Tk の確認なら `--button 反映しない` など）で閉じること、`closed: true` が返ること、Output#2 に「[Claude Codeブリッジ] ダイアログ…を押しました」が出ることを確認する。
5. ポップアップが無い状態で `dialogs` が `count: 0`、`tk_error: null`、`gui_pump: true` を返すことを確認する。
6. Tk ダイアログの確認: PokeCon の GUI で `simpledialog` の入力（例: コントローラー記録の登録名）を開き、`dialogs` に `kind: tk` と OK / Cancel が出ること、`dialog-answer --button cancel` で閉じることを確認する。
7. 終了確認: 録画中に × を押して「確認」が出たら `dialog-answer --button いいえ` で PokeCon が開いたままになることを確認する（「はい」は押さない）。
8. 他プロセスのポップアップ（`PokeConUpdateChecker.py` など）は一覧に出ないことを確認する。

## 再起動と副画面の開閉を CLI から行う `restart` / `pane-open` / `pane-close`

### この PokeCon の再起動 `restart`（ユーザーの許可がある場合だけ）

`pokecon_ctl.py restart` は Window.py の `restart_pokecon_same_settings`（現在の InputSet だけを
同じ設定で、録画を保護して通常終了→起動し直す。ゲームや他の PokeCon は終了せず、
HOME 入力や Commands の自動再開もしない）を GUI スレッドで呼びます。確認ポップアップは
**自動では押しません**。`dialogs` / `dialog-answer` で 1 つずつ明示的に答えます。

**Commands の実行中は再起動しません（2026-12-23 ユーザー指定）。** 主画面・副画面のどちらかで Commands が
動いている間（一時停止中・停止処理中も含む）は `409 command_running` で断り、`running` に画面と名前を返します。
確認は出さず、Commands も録画も止めません。再起動する時は、先に両方の画面を `stop` で止めます。
GUI の再起動ボタンも同じです。確認の間や録画の保護を待つ間に Commands が始まった時は、再起動の方を取りやめます。
関数の docstring どおり、AI が実行するのはユーザーから再起動の許可があるときだけです。

```bash
.venv314\Scripts\python.exe pokecon_ctl.py restart
```

「このPokeConの再起動許可」が出るのを `--wait` 秒（既定 20）まで待ち、出たら `dialog` と
`answer_with`（そのまま実行できる `dialog-answer` の行）を返します。

```bash
.venv314\Scripts\python.exe pokecon_ctl.py dialog-answer --button yes --title 再起動許可
```

「はい」のあと PokeCon は録画の保護を待ってから `exit()` に入ります。`exit()` は
「確認（Poke Controllerを終了しますか？）」を、録画の後処理中なら「録画保存処理中」を出すので、
`dialogs` で確認して同じように答えます（取り消すなら `いいえ`）。

```bash
.venv314\Scripts\python.exe pokecon_ctl.py dialog-answer --button yes --title 確認
```

| 項目 | 内容 |
| --- | --- |
| 流れ | `restart` → 「このPokeConの再起動許可」に `yes` → 録画の保護を待つ → `exit()` の「確認」に `yes` → 終了確定でブリッジ OFF（記述子が消え、以後の CLI は終了コード 2）→ 機器を閉じて同じ引数で起動し直す（`os.execv`）→ 起動後に `PokeCon_ブリッジON.bat`（起動直後のポップアップが出ていても通る）→ 副画面は snapshot に含まれないので `pane-open --input-set …` で開き直す。手動入力許可（Manual Control の許可）も OFF で起動する |
| `/status` の `restart` | `requested_at`、`result`（`null`＝確認待ち、`true`＝再起動へ進んだ、`false`＝Window 側の事前チェックで中止）、`finished_at`、`reason`（Commands の実行中で中止した時だけ）、`pending`（`true`＝終了の準備が続いている。`result` が `true` のまま `false` になったら、確認の「いいえ」か、途中で始まった Commands のために取りやめた。2026-12-24 追加）。中止理由はコマンドデバッグパネルのステータス／Output に出る |
| ブリッジ側の事前チェック（409） | `command_running`（主画面か副画面で Commands の実行中。`running` に一覧）、`restart_pending`（前の再起動が録画の保護を待っている）、`exiting`（終了処理中）、`no_input_set`（現在の InputSet が不明）。Window 側の中止（機器の接続処理中、実接続の Serial ポートを特定できない、はじめからの画面確認中）は `result: false` で分かる |
| 取り消し | どちらの確認でも `いいえ` を押せば PokeCon は開いたまま。ブリッジは ON のまま残り、`status` も通る |
| 初回だけ GUI | 2026-11-02 より前に起動した PokeCon（PID 23336 など）には `/restart` が無く `404 not_found` になる。最初の 1 回だけはユーザーが GUI（コマンドデバッグパネルの再起動、または × で終了して起動）で再起動する。その後はこの手順で回せる |
| 送らないもの | `restart` は Switch に入力を送らず、Commands の Start も停止もしない |
| 再起動後の最初の Start（2026-11-03 追加・実機未確認） | 再起動で起動した PokeCon は `_restart_needs_start_confirmation` が立ち、最初の Start（GUI・ブリッジとも）は Commands タブの埋め込み確認「再起動後の現在選択中Commandsを実行します…」（ボタン「内容を確認して実行」）を出すだけで戻る（`status` の `command.name` も前の Command のまま）。これまでブリッジは `requested: true` を返していたので、2026-11-03 09:30 の再起動後に主画面の `start` が何も起こさなかった。今後は `start` が `409 restart_confirmation`、`status.start_preview.restart_confirmation: true`。意図した Start なら `pokecon_ctl.py start --confirm-restart`（確認を済ませて Start）。修正前のブリッジ（09:30〜の PID 16020 など）では、埋め込み確認が出たあとに `run-dialog --include-hidden` で一覧（`source: quick_run_confirmation`）、`run-dialog --confirm --include-hidden`（複数なら `--id`）で「内容を確認して実行」を押す＝その場で Start する。`run-dialog` は 2026-11-03 から、別タブにあって見えていなくても配置済みの埋め込み確認を一覧に含める |
| 副画面を開いたままの再起動（2026-11-03 修正・09:30 実機確認済み） | 2026-11-03 08:55 の実機（PID 23456、副画面を開いたまま）では「再起動許可」「確認」に `yes` で終了したが、起動し直さなかった。原因: `exit()` は副画面を閉じ終わるのを待つため終了中の印（`_preview_shutdown_mode`）を立てずにいったん戻り、再起動の見張り `_command_debug_restart_exit_watch` がそれを「終了の取り消し」と取り違えて再起動の予約を消していた（このあと出た「確認」は予約が消えた後の普通の終了）。`os.execv` 自体は同じ起動の連鎖（bat→PowerShell→venv の python）で生き残ることを確かめた。修正: 副画面を閉じるのを待っている間（`_companion_exit_pending`）とクリップ解析の停止を待っている間は取り消し扱いにしない（`tests.test_pokecon_restart_integration` に 1 件追加）。修正前の PokeCon で副画面を開いているときは、`pane-close` してから `restart` する。実機確認（09:29〜09:30）: 修正前の PID 25636 で副画面を閉じて `restart` → 起動し直し（PID 14144）、修正入りの PID 14144 で副画面を開いたまま `restart` → 「再起動許可」「確認」に yes → 起動し直し（PID 16020、`--restart-state` 付き、主画面の Serial・カメラは自動で接続）。副画面は従来どおり `pane-open` で開き直す。主画面の Commands の選択は戻らない（v2 を選び直した） |

### 副画面を開く・接続する・閉じる `pane-open` / `pane-state` / `pane-close`

```bash
.venv314\Scripts\python.exe pokecon_ctl.py pane-open --input-set Switch_No3
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py pane-state
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py pane-close
```

| 項目 | 内容 |
| --- | --- |
| `pane-open` | 副画面が無ければ「2画面」ボタンと同じ `open_companion` で開く。`--input-set` を付けると保存済み InputSet 名を確認（無ければ `404 input_set_not_found`、候補一覧付き）→ 副画面のコンボボックスに設定 → 「接続」ボタンと同じ `connect()`。機器を開くのは別スレッドなので、CLI は `pane-state` を `--wait` 秒（既定 20）まで待って `connected` を返す。接続の失敗（カメラ／Serial／音声を一意に特定できない、他の画面で使用中、InputSet がキャプチャ機器でない）はポップアップではなく副画面の状態ラベルに出るので `status_text` で読める。別の InputSet に接続済みのときは `409 pane_connected`（閉じてから開き直す） |
| `pane-state` | `open` / `connected` / `busy`（接続中・録画保存中）/ `closing` / `input_set` / `status_text` / `command`（名前・実行中）/ `recording` / `input_sets`（保存済み名の一覧） |
| `pane-close` | 「閉じる」ボタンと同じ `close()`。副画面で Command 実行中は `409 command_running`（`--force` で停止して閉じる）、接続中・録画保存中は `409 pane_busy`。閉じ終わるまで `--wait` 秒（既定 10）待つ |
| `--pane` との関係 | これらは副画面そのものの管理なので `--pane` の指定は要らない（付けても無視） |

### 再起動・副画面開閉の実機確認手順（2026-11-02 追加・実機未確認）

1. 初回: 今動いている PokeCon は変更前のコードなので、Commands を止めた状態でユーザーが GUI から再起動する。起動後 `PokeCon_ブリッジON.bat`。
2. `pokecon_ctl.py pane-open --input-set <副画面の InputSet>` → `connected: true`、`status` の `panes["2"]` が `connected: true`。
3. 両方の画面の Commands が止まっていることを `status` で確かめる → `pokecon_ctl.py restart` → `dialog` に「このPokeConの再起動許可」が出る → `answer_with` の行を実行 → `dialogs` に「確認」が出る → `dialog-answer --button yes --title 確認` → PokeCon が終了して起動し直す（CLI は終了コード 2 になる）→ 20 秒ほど待って `PokeCon_ブリッジON.bat` → `status` の `pid` が変わっている。
4. もう一度 `restart` → 「このPokeConの再起動許可」に `dialog-answer --button no` → PokeCon は開いたまま、`status` が通る。主画面・副画面のどちらかで Commands を実行中の `restart` は、確認を出さずに `409 command_running` になり、Commands が動き続ける。
5. `pane-open` で副画面を開き直し、`pane-close` で閉じる。副画面で Command 実行中の `pane-close` が `command_running` で拒否されることも確認する。

## 2 台目の PokeCon（別プロセス・別プロファイル）で副画面の Switch を動かす

> **ユーザー判断で使わない（2026-11-02 15:05）。** PC のスペック不足のため、PokeCon を 2 つ起動する運用はしない。
> 1 回試したところ、主側の「2画面」が同じカメラを掴んでいて 2 台目が「CameraはほかのPokeConで使用中」になり、すぐ閉じた。
> 今は 1 つの PokeCon（主画面・副画面）で動かし、2 画面の干渉は v2 側（押し続け中に映像が止まったら入力を離して待ち直す）で吸収している。
> 以下の手順・`pokecon_profile.py`・`PokeCon_2台目起動.bat`・ブリッジの `input-set` は参考として残す（実機未確認のまま）。

主画面と副画面（CompanionPane）を同じプロセスで動かすと、片方の Step 切り替え（旧版の計画・画像の読み込み）で
GIL が埋まり、もう片方が「映像が古い」で安全停止することがある（2026-11-02 に 4 回以上）。
副画面の Switch（Switch_No3・COM6）を **2 つ目の PokeCon プロセス**（`Window.py --profile switch_no3`）で動かし、
ブリッジの `--profile` で操作すると、プロセスが分かれるので干渉しない。

### 一度だけの準備（ユーザー、または CLI）

InputSet は **プロファイルごと**（`SerialController/profiles/<profile>/input_sets.json`）なので、2 つ目の
プロファイルには Switch_No3 の InputSet をコピーする。PokeCon を起動せずに済むツールを用意した。

```bash
.venv314\Scripts\python.exe pokecon_profile.py copy-input-set Switch_No3 --from default --to switch_no3 --startup --copy-settings
```

| 項目 | 内容 |
| --- | --- |
| すること | `profiles/default/input_sets.json` の `Switch_No3` を `profiles/switch_no3/input_sets.json` にコピーし、起動時に選ばれる組み合わせセット（`PokeCon_Switch_No3`、無ければ作る）と、その録画プリセット（`recording_presets.json`）もコピー。`--startup` で `startup = {"prompt": false, "default": "PokeCon_Switch_No3"}` にするので、2 台目は起動時の InputSet 確認を出さずに Switch_No3 のカメラ・COM6 を開く。`--copy-settings` で `settings.ini`（Commands 開始位置パネルの配置など）も複製（無いときだけ） |
| 確認 | `pokecon_profile.py list` / `list --profile switch_no3` |
| GUI で設定が要るもの | 基本的に無し。YouTube アップロードを 2 台目でも使うなら `profiles/switch_no3/` に `youtube_channels.json` を用意する（コピー対象外） |
| ブリッジだけで済ませる場合 | 2 台目が起動していれば `pokecon_ctl.py --profile switch_no3 input-set Switch_No3 --from-profile default` で、その場で InputSet を取り込んで適用できる（起動時の既定にはならないので、次回も同じ手順が要る。既定にするのは上の `pokecon_profile.py`） |

### 起動

```bash
PokeCon_2台目起動.bat switch_no3
```

| 項目 | 内容 |
| --- | --- |
| 仕組み | `SerialController` で `..\.venv314\Scripts\python.exe Window.py --profile switch_no3` を実行する（通常のランチャー `PokeConRuntimeLauncher.ps1` はプロファイルを渡せない）。プロファイルの `input_sets.json` が無ければ上の準備コマンドを案内して終了 |
| 事前に | 主画面の PokeCon の「2画面」で同じ機器（Switch_No3 のカメラと COM6）を使っていると、2 台目は「CameraはほかのPokeConで使用中」の確認（Tk）になる。先に `pokecon_ctl.py pane-close` で副画面を閉じる |
| ブリッジ ON | 起動ごとに OFF。`PokeCon_ブリッジON.bat --profile switch_no3`（または `pokecon_ctl.py on --profile switch_no3`）。2 台とも ON のあとは、CLI に必ず `--profile switch_no3`（または `--pid`）を付ける。`on` を宛先なしで実行すると先に見つけた 1 台が受け取る |
| 操作 | `pokecon_ctl.py --profile switch_no3 status / frame / select / start / dialogs ...`。`--pane` は不要（2 台目では主画面＝Switch_No3） |
| メインツール | 60 fps の「メインツール」は 1 台だけ（CODEX_HANDOFF.md の複数 PokeCon 規則）。2 台目は InputSet のリソース設定どおり（通常は非メイン）。手動入力の所有者も最後に選択した PokeCon 1 台 |
| 再起動 | `pokecon_ctl.py --profile switch_no3 restart` は `--profile` を引き継いで起動し直す（`sys.argv` を再利用） |

### 2 プロセスで同じ Commands（SSR3_Story_v2）を動かすときの衝突点

| 場所 | 2 プロセスでの扱い |
| --- | --- |
| `profiles/<profile>/`（`settings.ini`・`input_sets.json`・`recording_presets.json`・`step_debug_rules.json`・`youtube_upload_queue/`・`*.lock`） | プロファイルごとに別。衝突しない |
| `profiles/active_input_sets.json`（＋ `.lock`） | 全 PokeCon 共有の機器・InputSet 登録簿（複数 PokeCon 用に設計済み）。同じカメラ／Serial を 2 台で開こうとすると確認ダイアログになる |
| 録画先 `D:\Recording\Switch_No2` / `D:\Recording\Switch_No3_sub` | InputSet ごとに別フォルダー。衝突しない。時間保持の削除も各プロセスが自分の録画先だけを対象にする |
| `SerialController/log/log_<起動時刻>.log`、`Captures/`、`CommandsRecording/`、`OperationSessions/` | 起動時刻・タイムスタンプで分かれる |
| `SSR3_Story_v2/run_config.json`・`start_confirmation.json` | **共有**。`start_step` などを片方のために変えると両方に効く。確認ファイルは `tools/confirm_start.py --uses 2` |
| `SSR3_Story_v2/run_reports/` | `live_log_<COM>.txt` / `last_<COM>.json` は接続ごとに別。`trace/` も `<開始時刻>_<接続>`。それ以外の集計ファイルがあれば要確認 |
| `Commands/**/__pycache__` | 両プロセスが同じ `.pyc` を書くが、Python が一時ファイル→置換で書くので実害なし |
| ブリッジの `enable_request.json` | 共有。宛先（`--profile` / `--pid`）付きで送る |
| `Template/`・`assets/catalog.json`・`vision/` | 読み取りのみ。衝突しない |

## 古い録画の自動削除（録画の時間保持） `recordings`

容量のため、実機録画は直近の数時間分だけ残す。PokeCon は **起動時**（15 秒後）と **Commands 停止のたび**（2 秒後）に、
保持時間より古い録画フォルダーを削除し、削除した内容を Output#2 に「[録画の時間保持]（startup / command_stop）削除 N 件 X GB …」と記録する。
実装は `SerialController/RecordingRetention.py`。2026-11-02 追加・実機未確認。

```bash
.venv314\Scripts\python.exe pokecon_ctl.py recordings
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py recordings --keep-hours 2
```

```bash
.venv314\Scripts\python.exe pokecon_ctl.py recordings --prune --dry-run
```

| 項目 | 内容 |
| --- | --- |
| 保持時間 | Recording タブ「古い録画を自動削除: 直近 N 時間」（Spinbox、既定 3、`settings.ini` の `[Recording] retention_hours`）。0 で無効。ブリッジ `recordings --keep-hours N`（`POST /recordings/retention`）でも変更でき、`settings.ini` に保存される |
| 対象 | 使用中の InputSet の録画先（Recording タブの保存先）と、その `secondary/`（副画面の録画）。フォルダー名が `YYYYmmdd_HHMMSS_ffffff` で始まる録画セッションだけ（通常の録画も、保護済みの `_Commands_merged` も）。名前にスタンプが無いフォルダーは触らない |
| 残すもの | 録画中・確定中の録画（`recorder.active` / `is_finalizing`、副画面の録画）、結合待ち・削除待ちの Commands 録画チャンク（`merge_pending` / `delete_pending` / `youtube_roll_pending`）、実行中の Commands セッションのチャンク（長時間の実行でも途中で消えない）、現在のチャンク、`mp4_finalize_job.json` が残る確定中フォルダー、結合途中の `..._Commands_merged.building-<id>`、YouTube アップロード待ち・中のフォルダー（`youtube_upload_queue` の `status` が completed / cancelled 以外） |
| 時刻 | フォルダー名のスタンプ（録画開始時刻）で判定する |
| 確認 | `recordings`（`GET /recordings`）は削除候補・残した理由・空き容量見込みを返すだけで削除しない。`recordings --prune`（`POST /recordings/prune`）で今すぐ削除、`--dry-run` で候補だけ。削除・失敗は Output#2 に記録 |
| 2 台運用 | 各プロセスが自分の録画先だけを掃除する（Switch_No2 と Switch_No3_sub は別フォルダー） |

### 実機確認手順（2 台目・録画保持。2026-11-02 追加・実機未確認）

手順 1〜6（2 台目）はユーザー判断で行わない（2026-11-02 15:05、上記）。手順 7（録画保持）だけが残っていて、録画の時間保持（既定 3 時間）は同日の再起動後の PokeCon（PID 23456）で有効になっているが、実機確認はまだ。

1. 主画面の PokeCon で副画面を閉じる（`pokecon_ctl.py pane-close`）か、副画面を開いていない状態にする。
2. `pokecon_profile.py copy-input-set Switch_No3 --from default --to switch_no3 --startup --copy-settings` を 1 回実行し、`pokecon_profile.py list --profile switch_no3` で Switch_No3・`PokeCon_Switch_No3`・`startup.default` を確認する。
3. `PokeCon_2台目起動.bat` で起動し、起動時の InputSet 確認が出ずに Switch_No3 のカメラと COM6 が開くこと（出た場合は `--profile switch_no3` で `dialogs` を確認）。
4. `PokeCon_ブリッジON.bat --profile switch_no3` → `pokecon_ctl.py list` に 2 台、`--profile switch_no3 status` が Switch_No3（COM6）、`--profile default status` が主画面のまま。
5. `--profile switch_no3 frame` が Switch_No3 の画面、`--profile switch_no3 start SSR3_Story_v2 ...` で 2 台目だけが動く（主画面に影響しない）。
6. 両方で v2 を実行し、片方の Step 切り替え時にもう片方の「映像が古い」安全停止が起きないことを確認する。
7. 録画保持: `recordings` で候補を見る → Recording タブの Spinbox と `recordings --keep-hours` の値が一致 → 保持時間を短くして `recordings --prune --dry-run` → `--prune` で削除され Output#2 に記録される → 録画中・結合中・結合待ちのフォルダーが残ることを確認。再起動後 15 秒と Commands 停止後 2 秒に自動で走ること。

## 画面ごとの Commands 再読込（`reload` / 「この画面のCommandsを再読込」、2026-11-03 追加・一部実機確認）

主画面で Command を実行したまま、副画面の Commands（例: `SSR3_Story_v2/studio/*.py`）だけを読み直して
次の Start から新しいコードで動かすための仕組み。逆に、副画面で実行中でも主画面の Reload ができる。

### 方式と理由

- 従来の Reload（`CommandLoader.reload`）は、共有の `Commands.PythonCommands.*` モジュールを
  `importlib.reload` でその場で実行し直す。実行中の Command の関数はそのモジュールのグローバルを
  参照し、関数の中の遅延 import（v2 の `from .studio import runtime` など）も同じモジュールを引き直すので、
  片方の画面の Reload がもう片方で動いているコードを途中で差し替えてしまう。そのため以前は
  どちらかの画面で実行中なら Reload を拒否していた。
- 2026-11-03 から副画面は、選んだ Command を**副画面専用の別名パッケージ**
  `_pokecon_pane_2_g<世代>`（`Commands` の写し）の下にソースから import し直した**私的コピー**で動かす
  （`SerialController/PaneCommandLoader.py`）。相対 import（`.studio.runtime`）はその別名パッケージの中で
  解決されるので、主画面のモジュールを一切実行し直さず、主画面の Reload も副画面のコピーに触れない。
  共通の土台（`Commands.PythonCommandBase` / `Keys` / `CommandBase` など）は別名で同じものを指す
  （複製しない）ので、`issubclass` や Sender はそのまま使える。
- 「Start のたびに読み直す」方式にしなかったのは、ボタンで読み直したときだけコードが変わるほうが、
  2 台で同じ Command を回しているときに意図しない版の混在が起きないため。
- 副画面の読み込み（import）は Tk スレッドではなく `CompanionCommandLoad` スレッドで行い、
  主画面の表示を止めない（v2 は約 0.2 秒。ZA_story のような巨大ファイルは数秒かかりうる）。

### 動き

| 項目 | 内容 |
| --- | --- |
| 副画面の「この画面のCommandsを再読込」 | 副画面の Start / Stop の並び。新しい世代を作り、選択中の Command をすぐ別スレッドで読み込む。状態欄に「再読込しています（第N版）」→「再読込しました（第N版）…次のStartから新しいコードで動きます。」、失敗なら「読み込みに失敗しました: …」（ログ欄にも残る）。副画面で実行中・開始確認中・読み込み中は拒否（主画面の実行は関係ない） |
| 副画面の Start | その世代でまだ読み込んでいない Command なら、先に別スレッドで読み込んでから自動で Start する（状態欄「読み込んでいます」）。読み込み中の Stop は待っている Start を取り消す。PokeCon 起動後の最初の副画面 Start も同じ（その時点のファイルを読む） |
| 主画面の Reload | 主画面のモジュールだけを従来どおりその場で読み直す（ボタン「Reload」はそのまま。ツールチップを「主画面の…」に変更）。副画面が私的コピーで実行中でも通る。副画面の一覧（名前）だけ更新し、副画面のコードは副画面の再読込まで変わらない |
| 副画面が共有部品を使っている時の主画面の Reload（2026-11-22 変更） | 副画面の Command が、主画面と共有のモジュール（`from Commands.PythonCommands.X import Y` の**絶対 import**で読んだもの）をモジュールのグローバルに持っているときは、**主画面で選択中の Command のファイルだけ**を読み直す（`CommandLoader.reload_only`）。LocalFunction・Pokemon_Template などの共有部品、サンプル、MCU の Commands は読み直さない。読み直すファイルが共有部品の読み直しを求めた時（版の確認）は失敗として前のコードのままにし、Output#2 に理由を出す。共有部品の変更を反映するには両画面を止めて Reload する。副画面が私的コピーでない時と、選択中の Command 自体を副画面が共有している時は、従来どおり「副画面を停止してからReload」と拒否する。SSR3_Story_v2 は相対 import だけなので該当しない（オフラインで確認済み） |
| 古い世代 | 直前の世代は `sys.modules` に残す（前の Command が残したスレッドの遅延 import のため）。2 つ前より古い世代は外す。副画面を閉じると全部外す |

### ブリッジ・CLI

| 操作 | 結果 |
| --- | --- |
| `pokecon_ctl.py --pane 2 reload` | 副画面だけ再読込。`{"requested": true, "pane": "2", "generation": N, "loading": "<Command名>"}`。副画面で実行中は `409 command_running`、開始確認中は `409 not_idle`、読み込み中は `409 commands_loading`。主画面が実行中でも通る |
| `pokecon_ctl.py reload`（= `--pane main reload`） | 主画面だけ再読込（従来の Reload）。主画面で実行中は `409 command_running`。副画面が共有部品を使って実行中なら、選択中の Command だけ読み直して `only_modules` を返す。読み直せない場合（上の拒否の条件）は `409 command_running` |
| `pokecon_ctl.py --pane 2 commands` | `reload: {generation, loaded_at, modules, error, loading, running_private_copy}` を追加。`loaded` は副画面の読み込み中だけ `false`。読み込みの完了・失敗の文面は `pane-state` の `status_text` か `--pane 2 output` |
| `--pane 2 start` | 副画面の読み込み中は `409 commands_loading`。未読み込みなら `requested: true` のあと読み込み→開始（`--pane 2 commands` の `running` で確かめる） |
| 古い PokeCon（2026-11-03 より前に起動） | `--pane 2 reload` は `/commands?pane=2` に `reload` が無いことを見て `409 pane_reload_unsupported`（主画面の Reload を押さない）。再起動すれば使える |

### 画面ごとの再読込の実機確認手順（2026-11-03 09:05 PID 25636 で 1〜3 と、両画面停止中の 5 相当・8 相当を確認。4〜8 の「相手が実行中」は未確認）

確認済み（両画面とも Command 停止中）: `--pane 2 commands` に `reload`（第0版）→ `--pane 2 select` で v2 を選び
`--pane 2 reload` が `generation: 1`・`loading: <v2>` を返し、約 1 秒後に状態欄「再読込しました（第1版）」、
`modules` に v2 の入口、`error` 空。続けて主画面の `reload` が通り（Output#2「Finished reloading command modules.」）、
副画面は第1版のまま。もう片方の画面の実行中に通ること・自分の画面の実行中に拒否されることは、次の実機実行で確かめる。

本体（`Window.py` / `CompanionPane.py` / `ExternalControlBridge.py` / `PaneCommandLoader.py`）の変更なので、
PokeCon の再起動まで反映されない。2 台とも止めてよいときに再起動する。

1. PokeCon を再起動し、副画面を開いて接続する。`PokeCon_ブリッジON.bat` でブリッジを ON にする。
2. 副画面に「この画面のCommandsを再読込」ボタンがあること、主画面の Reload のツールチップが
   「主画面の…」になっていることを確認する。
3. `pokecon_ctl.py --pane 2 commands` に `reload`（`generation: 0`）が出ることを確認する。
4. 主画面で SSR3_Story_v2 を Start（`tools/confirm_start.py` → `pokecon_ctl.py start`）し、実行中にする。
5. `pokecon_ctl.py --pane 2 reload` が `requested: true`・`generation: 1` を返し、主画面の Command が
   止まらない（`pokecon_ctl.py commands` の `running` が true のまま、主画面の Switch の動きも途切れない）ことを確認する。
   副画面の状態欄（`pokecon_ctl.py pane-state` の `status_text`）が「再読込しました（第1版）」になる。
6. 副画面用に v2 の `studio/*.py` を変えた（例: `live_log` に出す文言）うえで、もう一度
   `pokecon_ctl.py --pane 2 reload` → `--pane 2 start` し、副画面の実行ログ（`run_reports/live_log_<副画面の接続>.txt`）
   に新しいコードの動きが出て、主画面のログ（`live_log_<主画面の接続>.txt`）は古いコードのままであることを確認する。
7. 副画面の実行中に `pokecon_ctl.py --pane 2 reload` が `409 command_running` になることを確認する。
8. 主画面を止め、副画面を実行中のまま主画面の Reload（GUI か `pokecon_ctl.py reload`）が通り、
   副画面の Command が止まらないことを確認する。
9. 副画面の読み込み中（「読み込んでいます」の間）に `--pane 2 start` が `409 commands_loading` になることは、
   読み込みが短い（v2 は約 0.2 秒）ので確認できなくてよい。

## HTTP API

すべて `http://127.0.0.1:<port>`、ヘッダー `X-PokeCon-Token: <token>`、
POST は JSON ボディ。`/controls` `/disable` `/dialogs` `/dialog/answer` `/restart` `/pane/*` `/input-set` `/recordings*` 以外は
JSON ボディまたはクエリの `pane`（省略時 `main`、副画面は `2`）で対象画面を選べる。

| メソッド | パス | 内容 |
| --- | --- | --- |
| GET | `/status` | 有効状態、Serial、実行中 Command、カメラ FPS、保持中入力、`enabled_by`（`gui` / `request_file`）、対象の `pane`、使える画面一覧 `panes`（pane ごとの `available` / `serial_open` / `connected` / `camera` / `command` / `held`） |
| GET | `/controls` | 使えるコントロール名と上限 |
| POST | `/press` | `{"controls":["A"],"ms":150,"repeat":1,"interval_ms":300,"wait_after_ms":0,"pause_command":false,"allow_long_home":false}` |
| POST | `/hold` `/release` | `{"controls":[...]}` |
| POST | `/neutral` | ブリッジが保持している入力をすべて離す。`{"reset": true}`（CLI `neutral --reset`）は画面上コントローラーの保持も消し、全部離したパケットを送って手動オーバーライドを終える（下記「入力が届かないときの立て直し」） |
| POST | `/stick` | `{"stick":"L","angle":90,"mag":1.0,"ms":500}`（`ms` なしで保持） |
| POST | `/sequence` | `{"steps":[{"press":"A","ms":150},{"wait":500},{"hold":"ZL"},{"release":"ZL"},{"neutral":true}]}` |
| GET | `/frame?scale=0.5&format=png&crop=x,y,w,h` | 現在のカメラフレーム（PNG/JPEG）。`crop` は元映像のピクセルで切り出してから `scale`。`X-Frame-Width/Height/Crop` ヘッダー付き |
| GET | `/commands` | 読み込まれている Commands と選択中 |
| POST | `/command/select` | `{"name":"ZA_story","tab":"Python Command"}`。主画面の Filter（タグの絞り込み）や Samples 非表示で一覧に出ていない読み込み済みのコマンドは、Filter を「-」（全部）にして（Samples 配下なら「Samples配下を表示」も ON にして）一覧へ出してから選ぶ。変えたものは返り値の `revealed`（`filter` / `filter_before` / `show_samples`）。`/command/start` に `name` を付けた時も同じ（2026-11-21 追加） |
| POST | `/command/start` `/command/stop` `/command/reload` | GUI の Start / Stop / Reload と同じ（確認ダイアログは GUI 側に出る）。`/command/reload` は `pane` の画面だけを再読込（`pane=2` は副画面の「この画面のCommandsを再読込」、返り値に `generation` と `loading`）。`/command/start` に `step` / `debug` / `confirm`（と `wait`）を付けると、開始 Step・デバッグ項目を選んで（`confirm` のときだけ）開始する（上の「開始 Step とデバッグ項目を指定して開始する」） |
| GET | `/output?panel=2&tail=50` | Output パネル末尾（`1` か `2`）。左右の枠に `Analysis` を割り当てている間、その内容は Output#2 ではなくその枠に出る |
| GET | `/dialogs?include_hidden=0` | この PokeCon が出しているポップアップ（Tk の Toplevel とネイティブ `#32770`）の一覧 |
| POST | `/dialog/answer` | `{"button":"OK","id":"win:0x1234","title":"確認"}`（`button` 必須。`id` / `title` は複数あるときの選択）。押した内容は Output#2 に記録 |
| GET | `/start-preview` | 開始画面の確認（埋め込み・ダイアログ版）の保留状態とボタンの有効／無効 |
| POST | `/start-preview` | `{"action":"confirm"|"cancel","id":"tk:..."}`。「確認して実行」／「キャンセル」を押す（無効なら `409 button_disabled`） |
| GET | `/run-dialog` | Start / Reload を止めている Step 実行設定（`_command_run_dialog`、withdrawn でも）・開始位置ダイアログ・埋め込み確認の状態 |
| POST | `/run-dialog` | `{"action":"cancel"|"confirm"|"activate","id":"tk:..."}`。キャンセル（無ければ × 相当）／開始／`activate()` |
| POST | `/run-dialog/select` | `{"step":"3_STORY_CANARI_28","debug":{"ResetDebug":true,"BATTLE_DEBUG":false},"confirm":false,"id":"tk:..."}`。開いている開始位置ダイアログ（無ければ Commandsタブ表示のパネル）で開始 Step・デバッグ項目を選び、選択後の値を返す。`confirm` のときだけ開始ボタンを押す。`pane=2` は `404 no_run_dialog` |
| GET | `/run-dialog/steps?filter=CANARI&limit=100&name=` | 開始 Step の候補とデバッグ項目（今の値）。`pane=2` は副画面で選択中の Command のソースから |
| GET | `/input-set` | このプロファイルの InputSet 一覧・使用中・組み合わせセット・起動設定 |
| POST | `/input-set` | `{"name":"Switch_No3","from_profile":"default"}`。InputSet を適用（GUI の呼び出しと同じ。`from_profile` で別プロファイルから取り込み） |
| GET | `/recordings` | 録画の時間保持: 保持時間・削除候補・残す理由（削除しない） |
| POST | `/recordings/retention` | `{"hours":2}`。保持時間を変更して保存 |
| POST | `/recordings/prune` | `{"dry_run":false}`。保持時間より古い録画フォルダーを今すぐ削除 |
| POST | `/restart` | Window の `restart_pokecon_same_settings` を GUI キューに入れる（確認ポップアップは `/dialogs` + `/dialog/answer` で答える）。結果は `/status` の `restart` |
| GET | `/pane/state` | 副画面の `open` / `connected` / `busy` / `input_set` / `status_text` / `input_sets` |
| POST | `/pane/open` | `{"input_set":"Switch_No3"}`（省略すると開くだけ）。副画面を開き、保存済み InputSet で接続を始める |
| POST | `/pane/close` | `{"force":false}`。副画面を閉じる（Command 実行中は `force` が必要） |
| POST | `/disable` | ブリッジを OFF にする |

エラーは `{"error": "<code>", "message": "..."}`（2026-11-10 から、エラーによっては `near` / `available` などの追加項目も同じ JSON に入る）。主な code:
`disabled` `bad_token` `foreign_window`（403）、`bad_control` `bad_duration` `home_too_long` `bad_pane` `bad_button`（400）、
`no_dialog` `no_button` `input_set_not_found` `profile_not_found` `no_start_preview` `no_run_dialog`（404）、`command_running` `serial_closed` `not_idle` `no_pane` `pane_busy`
`ambiguous_dialog` `button_disabled` `restart_pending` `exiting` `no_input_set` `pane_connected` `pane_closing`
`start_preview_pending` `run_dialog_pending` `commands_loading`（409）、`bad_input_set` `bad_hours`（400）、
`busy` `no_fresh_frame`（503）、`gui_timeout`（504）。開始 Step 指定（2026-11-10）: `step_not_found` `unknown_debug_option`（404）、
`ambiguous_step` `no_run_settings` `run_dialog_not_ready` `preview_pending` `started_without_dialog` `debug_not_shown`（409）、
`bad_debug` `bad_step` `unsupported_step` `bad_wait` `bad_limit`（400）、`no_run_options` `no_run_config`（503）、`run_dialog_timeout`（504）。

## 実機確認手順

ソース変更は起動済みの PokeCon に反映されないので、必ず再起動して確認します。

1. PokeCon を再起動し、Manual Control → Software にチェックボックスと
   「ブリッジ: OFF（起動時は常にOFF）」が出ることを確認する。
2. チェック OFF のまま `pokecon_ctl.py list` が空、`status` が終了コード 2 になることを確認する。
3. チェックを ON にし、状態が「ブリッジ: ON 127.0.0.1:<port> …」になること、
   `%LOCALAPPDATA%\PokeConModifiedExtension\control_bridge\<PID>.json` ができることを確認する。
4. `press A --ms 150` で Switch に A が 1 回届くこと、`press UP` で十字キー、
   `stick L --angle 90 --ms 500` で左スティック上が約 0.5 秒入ることを確認する。
5. Command 実行中に `press A` が `command_running` で拒否されること、
   `--pause-command` 付きで入るあと Command が再開することを確認する。
6. チェックを OFF にし、記述子ファイルが消え CLI が到達不能になることを確認する。
7. 保持（`hold ZL`）中に OFF にしたとき、Switch 側で ZL が離れることを確認する。
8. 複数 PokeCon で ON にし、`list` が両方を示し `--pid` で狙った方だけ動くことを確認する。
9. × で終了したとき記述子ファイルが残らないことを確認する。
10. 表示 FPS の既存要件（CODEX_HANDOFF.md）に変化がないことを確認する。
11. チェック OFF の状態で `PokeCon_ブリッジON.bat` をダブルクリックし、数秒以内にチェックが入り
    「ブリッジ: ON …」になること、bat の窓に `"enabled_by": "request_file"` を含む status が出ることを確認する。
12. PokeCon を終了した状態で `pokecon_ctl.py on --wait 3` が終了コード 2 になり、
    `control_bridge\enable_request.json` が残らないことを確認する。

## 入力が届かないときの立て直し `neutral --reset`（2026-11-05 追加・実機未確認）

2026-11-05 01:30〜03:05、主画面だけブリッジの `press` が Switch に届かなくなった（タイトル画面で A・PLUS・ZR が効かない。
`serial_open: true`・`last_error` なし・`wire_holds: []`）。PokeCon の再起動（03:07）でも直らず、その後の再起動（PID 21748）の後
（05:58）は届いた。原因は分かっていない。主画面のブリッジ入力は、画面上コントローラーが保持している入力（土台）に重ねて送り、
土台か保持が残っている間は手動オーバーライドを持ち続けるので、ユーザーに GUI で離してもらわなくても立て直せるようにした。

| 項目 | 内容 |
| --- | --- |
| 使い方 | `pokecon_ctl.py neutral --reset`（副画面は `--pane 2`。Command 実行中は `--pause-command` が要る） |
| すること | 送信ワーカーの上で、画面上コントローラーの保持（`_software_controller_state`）を消す → ブリッジの保持を消す → 全部離したパケットを 1 回送る → Sender の手動オーバーライドを終える（Commands がまた書ける）→ 画面上コントローラーが一時停止させた Command を再開する |
| 返り値 | 通常の入力の結果に `cleared_on_screen`（消した画面上コントローラーの保持） |
| `/status` に追加 | `on_screen_controls`（画面上コントローラーの保持＝ブリッジの入力の土台）、`manual_override`（`sender` / `on_screen` / `bridge` のどれがオーバーライドを持っているか）、`serial_port`（実際に開いている Serial ポート名） |
| 入力が効かないときの順番 | `status` で上の 3 項目を見る → `neutral --reset` → `press` を試して `frame` で確かめる → それでも効かなければ `restart`（このリポジトリでの PokeCon の再起動はユーザー許可済み 2026-11-05。PokeCon_Origin の CLAUDE.md 6 節） |
| 反映 | 2026-11-05 05:55 の変更。それより前に起動した PokeCon では `reset` を無視して普通の `neutral` になる（返り値の `steps` が `neutral` なら未反映） |

## 既知の制約

- 画面上コントローラーをマウスで操作すると、その状態が最新として送られるため、
  ブリッジ側の `hold` は離れる。`/status` の `wire_holds` が実際の送信状態。
- `/command/start` は GUI の Start と同じ確認ダイアログを出すことがある。
  要求自体は `requested: true` で即時に返るので、続けて `dialogs` で確認し `dialog-answer` で応答する
  （2026-11-02 まではダイアログは GUI 側で操作する必要があった）。
- ブリッジは対象 PokeCon を前面に出さない。手動入力オーナー要件（CODEX_HANDOFF.md）には触れない。
- 副画面には画面上コントローラーの状態（土台）が無い。副画面の Controller 窓や映像上のマウススティックで
  送った入力はブリッジの保持と調整されないため、同時に使うとブリッジ側の `hold` が離れることがある。
- 副画面の Commands は私的コピー（`_pokecon_pane_2_g<世代>`）で動く。Command が絶対 import
  （`from Commands.PythonCommands.X import Y`）で読むモジュールは主画面と共有のまま（その場合は主画面の Reload を
  副画面の実行中に拒否する）。関数の中だけで絶対 import しているものは検出できないので、そうした Command を
  副画面で動かしている間は主画面の Reload を避ける。私的コピーの分だけメモリーを使う（ZA_story 級は数十 MB）。
- 副画面の `--pane 2` は 2026-11-02 07:20 に `status` / `frame` / `select` / `start` を実機確認（PID 18712、Switch_No3 COM6）。
  `press` 単体、hold 中の OFF 解放、閉じた後の `no_pane` は未確認（上記手順で確認する）。

## テスト

```bash
.venv314\Scripts\python.exe -m unittest tests.test_external_control_bridge
```

```bash
.venv314\Scripts\python.exe -m unittest tests.test_pane_command_loader
```

```bash
.venv314\Scripts\python.exe -m unittest tests.test_external_control_run_selection
```

2026-11-10: 開始 Step・デバッグ項目の指定で `tests.test_external_control_run_selection`（11 件）を追加。照合・`--debug` の解釈・
近い候補・同名の曖昧さ、開始位置ダイアログのボタン（「開始をやめる」の修正）、副画面の `start_run_config`（1 回だけ適用・断られた
Start で捨てる）とブリッジ経由の副画面 `start --step`（`--confirm` なしは押さない）、古い PokeCon への CLI の拒否、
画面外の Tk で本物の `CommandStartPanelHost` / `CommandQuickRun`（ダイアログ配置: 不正な名前で何も押さない →
`start --step --debug` でダイアログに反映・未確定 → 1 項目だけ変更 → `--confirm` で「この内容で開始」、1 回での開始、
`run-dialog --cancel`、`--list-steps`／Commandsタブ表示: `--confirm` まで Start しない）と、本物の
`Window._prompt_command_run_settings`（`start --step` で開いた Step実行設定を選択して「この設定で開始」）を確認する。

2026-11-03: 画面ごとの再読込で `tests.test_external_control_bridge` に 2 件追加（画面ごとの reload と相手側の実行、
古い PokeCon での CLI の拒否）・既存 1 件を更新。`tests.test_pane_command_loader`（13 件）は一時フォルダーの
デモ Command で、私的コピーが主画面のモジュールと別物であること、再読込で新しいファイルを読み、実行中の古い世代の
遅延 import は古いまま動くこと、主画面のその場 Reload が副画面のコピーを変えないこと、共通の土台は別名で共有、
絶対 import の共有モジュールの検出、読み込み失敗、`CompanionPane` の再読込→読み込み→Start・Stop での取り消し・
失敗表示（Tk なしの代役 self）を確認する。

65 件（ブリッジ本体 31 ＋ 副画面 `pane` 8 ＋ ポップアップ 10 ＋ 再起動・副画面開閉 3 ＋ ON 中の idle 反映・副画面 Start の確認フック 2 ＋ wait だけの要求 2 ＋ 開始画面の確認 3 ＋ Step 実行設定ダイアログ 2 ＋ 保留中の reload 1 ＋ InputSet・録画保持 3）。別途 `tests.test_recording_retention`（6 件）と `tests.test_pokecon_profile`（3 件）。副画面のテストは `FakeCompanionPane`（独自 Sender・Camera・
Commands・ログ欄）で、pane の切り替え、副画面なし時の `no_pane`、副画面の Command 実行中拒否と
`pause_command`、`frame` が副画面のカメラから来ること、`start` / `stop` / `select` / `output` が副画面に
向くこと、CLI の `--pane` / `POKECON_BRIDGE_PANE` / `list` の `panes` を確認する。
ポップアップのテストは、画面に何も出さないために `#32770` のダイアログを非表示・画面外に作る
`HiddenNativeDialog`（`CreateDialogIndirectParamW`）と、画面外に置いた Tk の `Toplevel` を使う。
ネイティブの一覧と `WM_COMMAND` での応答、Tk の一覧と `invoke()`、ブリッジ専用 Tk ポンプ経由の
HTTP 往復、`TCL_SERVICE_ALL` 中のネイティブなモーダルループで `after` が回ること、`Window.py` で
ブリッジ・ポーリング・ポンプが起動時のポップアップより前に始まることを確認する。
