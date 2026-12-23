# Claude Code 用の読み込みルール（PokeCon）

このリポジトリは生成物・ログ・バックアップが容量の大半を占める
（`.codex_tmp` 約4万ファイル、`SerialController/log` 約300件、50〜64MB の `*.project.json` など）。
Claude Code はコンテキストを無駄にしないため、以下を守る。

Codex 向けの共通ルールは `AGENTS.md` を参照する（下記 1 の置き換え以外は Claude Code でも有効）。

@AGENTS.md
@Poke-Controller-Modified-Extension-master/AGENTS.md

## 1. CODEX_HANDOFF.md は全文を読まない

`Poke-Controller-Modified-Extension-master/CODEX_HANDOFF.md` は約840KB・約1,600行あり、
先頭から `## ユーザーが確定した表示FPS要件` の直前までは日付付きの作業ログ（約390件）。
AGENTS.md の「最初に CODEX_HANDOFF.md を読む」は、Claude Code では次の部分読みに置き換える。

- 見出し一覧を取る:
  `grep -n '^## ' Poke-Controller-Modified-Extension-master/CODEX_HANDOFF.md`
- 表示 / 録画 / 音声 / FPS / MP4 / 複数 PokeCon に関わる変更のときだけ、
  「ユーザーが確定した表示FPS要件」「手動操作のアクティブPokeCon要件」
  「メイン表示・録画MP4の最優先確定仕様」「必須の実機確認手順」の各節を
  Read の offset / limit で部分的に読む。
- 上記に関係しないタスクでは CODEX_HANDOFF.md を読まない。
- 過去の作業経緯が必要なときは、日付やキーワードで `grep -n` した行だけを読む。
- FPS 修正を unit test だけで「完了」と言わない、というルール自体は有効。

## 2. 読まないもの

`.claude/settings.json`（リポジトリ直下）とユーザー設定 `~/.claude/settings.json` の
`permissions.deny` で Read ツール（Grep / Glob の検索も含む）を拒否している（詳細は本書 5）。
Bash の cat / grep / find / rg でも同じ場所を対象にしない
（rg は `--glob '!**/log/**'` のように除外する）。

- Codex の一時・退避: `.codex_tmp/`, `_codex_tmp/`, `artifacts/`,
  `Poke-Controller-Modified-Extension-master/.codex_tmp/`, `.../.codex_backups/`
- 仮想環境・キャッシュ: `.venv*/`, `__pycache__/`, `*.pyc`, `.pytest_cache/`, `.video_analysis/`
- ログ: `*.log`, `log/`, `SerialController/log/`, `SerialController/Controller_Log/`
- 実行時の記録・キャプチャ: `SerialController/Captures/`, `Captures_Area/`, `Recordings/`,
  `OperationSessions/`, `CommandsRecording/`, `ExecutionPaths/`, `Debug_A_Check/`, `AiAssist/`,
  `ZA_STORY_RESET_AUDIT_*/`, `ZA_STORY_VIDEO_COVERAGE_*.json`, `profiles/**/*.lock`, `*.bad`
- ZA_story の調査モードの画面・生ログ（2026-11-10 追加）: `A_Miss_Check/**/frames/`,
  `A_Miss_Check/**/misses.jsonl`, `Supplemental_Audit/**/frames/`, `Supplemental_Audit/**/events.jsonl`
  （集計の `summary.md`・`report.md`・`REPORT.md`・`summary.json` は読んでよい。画面は必要な1枚だけ指定して読む）
- 監査レポートの証跡: `reports/**/*.html`, `reports/**/evidence/`, `reports/**/*_evidence/`,
  `reports/**/source/`, `reports/**/*.patch`, `*.diff`
  （`reports/**/*.md` と JSON、参照テンプレート画像は読んでよい）
- SSR の生成物: `SSR/**/recording.raw.*`,
  `SSR/**/test_results/`, `SSR/**/run_reports/`, `SSR/**/_archive/`（退避した古い版・作業ファイル）
  （`SSR/**/*.project.json` の除外は 2026-11-28 に外した。ユーザー「見えるようにしてそのままとしてよい」。
  v2 の最新版の行のファイルは 50〜64MB あるので全文は Read せず、json で必要な所だけ取り出す）
- バックアップ・一時: `*.bak`, `*.tmp`, `bk/`, `DevStudio/Backups/`,
  `Poke-Controller-Modified-Extension-master.zip`
- バイナリの配布物・動画: `*.zip`（`PythonCommands/ZA/ZA_story.zip` 約25MB、
  `Template/ZA_Story_PIC.zip` 約15MB など）, `*.mp4`

除外を一時的に外す必要があるときは、ユーザーに確認してから
両方の settings.json の該当行を外す。

## 3. 巨大ソースは部分読み

次のファイルは全文 Read せず、`grep -n` で行を特定して offset / limit で読む。

- `SerialController/Window.py`（約1.6MB）
- `SerialController/Commands/PythonCommands/ZA/ZA_story/ZA_story.py`（約2.8MB）
- `tests/test_automation_features.py`（約2.1MB）
- `SerialController/YouTubeArchive.py`, `SerialController/Recording.py`（100KB 超）
- `SerialController/Commands/PythonCommands/SSR/SSR3_Story/SSR3_Story.py`（約2.9MB）
- SSR の大きな JSON データも同様: `SSR3_Story/vision_source_bindings.json`（約7.8MB）、
  `SSR3_Story/vision_story_plan.json`（約5.6MB）、`SSR3_Story_v2/assets/catalog.json`（約3.4MB）

## 4. 検索時の注意

- `SerialController/Commands/PythonCommands/*` は `.gitignore` 対象だが、
  `ZA/ZA_story` や `Pokemon_Template` など必要なファイルが入っている。
  `.gitignore` を「読まなくてよい」判断の基準にしない。基準は本書 2 の一覧。
- Grep ツールでリポジトリ全体を検索すると `.gitignore` 対象は結果に出ない
  （`ZA_story.py` などが見つからない）。その配下を探すときは `path` に
  そのフォルダーを直接指定する。直接指定すれば検索される。

## 5. セッションの開始場所

- リポジトリ直下の `.claude/settings.json` の除外設定は、セッションを `C:\PokeCon\PokeCon_Origin`
  で開始したときだけ有効（サブフォルダーで開始すると読み込まれない）。
- そのため同じ一覧を絶対パス（`Read(//c/PokeCon/PokeCon_Origin/...)`）でユーザー設定
  `~/.claude/settings.json` にも入れてある（2026-11-18 追加）。こちらはどのフォルダーで開始しても効く
  （`ZA/SV_okurimono` で開始したセッションで、拒否されることを確認済み）。
- 除外を追加・変更するときは、両方のファイルに同じ行を入れる。
  `A_Miss_Check` / `Supplemental_Audit` の `frames/` は、必要な1枚だけ読めるよう、あえて拒否していない。
- Bash / PowerShell の cat・grep・Get-Content などは拒否の対象外なので、本書 2 の一覧は自分でも守る。
- この CLAUDE.md 自体は親フォルダーから継承されるので、サブフォルダーでも読み込まれる。

## 6. PokeCon の操作は ComputerUse ではなくブリッジ CLI を使う

PokeCon 本体の操作（Switch へのボタン・スティック入力、Commands の Start / Stop / Reload、
カメラ映像のフレーム取得、Output パネルの読み取り）は
`Poke-Controller-Modified-Extension-master/pokecon_ctl.py` で行う。
ComputerUse（画面のクリック・スクリーンショット）はブリッジが使えないときの最後の手段にする。

- ブリッジは PokeCon の Manual Control タブ「Claude Code操作を許可（127.0.0.1ブリッジ）」が
  ON のときだけ動く。起動時は常に OFF。OFF のとき CLI は終了コード 2（`unreachable`）を返す。
  起動中の PokeCon は `PokeCon_ブリッジON.bat`（`pokecon_ctl.py on`、2026-11-02 追加）で ON にできる。
  それより前に起動した PokeCon では効かないので、その場合はユーザーに GUI での ON を依頼する。
- 実行例（`Poke-Controller-Modified-Extension-master` で）:
  `.venv314\Scripts\python.exe pokecon_ctl.py status` /
  `press A --ms 150` / `press UP` / `stick L --angle 90 --ms 500` /
  `seq A:150 wait:500 B:150` / `frame --out frame.png --scale 0.5` /
  `stick L --angle 90 --ms 300 --snap after.png --snap-delay-ms 200`（操作直後の画面を保存）/
  `frame --out map.png --crop 400,200,480,270`（範囲切り出し）/
  `commands` / `start NAME` / `stop` / `reload` / `output --tail 40` / `off`
- 開始の画面の別タブ（主画面）・「実行内容」（副画面）も画面クリックせずに選べる（2026-12-06 F134）:
  `start NAME --mode KEY --confirm`（例 SSR3_Story_v3 のトレード `trade_send` / `--pane 2` で `trade_receive`。NAME は `commands` の一覧どおり `"SSR3_Story_v3 (SSR/SSR3_Story_v3/Command/SSR_Story)"`）。
  タブの確認（セーブの上書きなど）は押さずに返るので、文面を読んでから `run-dialog --confirm --id <tab_start.id>`。
- 映像を見ながら操作するときは、スクリーンショットではなく `frame` / `--snap` で保存した PNG を
  Read ツールで開いて判断する（PokeCon を前面に出す必要はない）。
- Command 実行中の入力は `command_running` で拒否される。必要なときだけ `--pause-command` を付ける。
- 複数 PokeCon が ON のときは `--pid` か `--profile` で対象を選ぶ（`list` で一覧）。
- `press` が効かない（`frame` で画面が変わらない）ときは、ユーザーに GUI で離してもらう前に自分で
  `status`（`on_screen_controls` / `manual_override` / `serial_port`）→ `neutral --reset` → `press` を試す。
  それでも効かなければ `restart`（2026-11-05 追加。EXTERNAL_CONTROL_BRIDGE.md「入力が届かないときの立て直し」）。
- 仕様・保護・実機確認手順は `Poke-Controller-Modified-Extension-master/EXTERNAL_CONTROL_BRIDGE.md`。
- PokeCon 本体（`Window.py` など）を変更したときは再起動が必要。
- **PokeCon の再起動はユーザー許可済み（ユーザー指示 2026-11-05）。** 入力が届かない・本体の変更を反映するなど
  必要なときは、聞かずに `pokecon_ctl.py restart` → `dialog-answer --button yes`（「再起動許可」「確認」）→
  `PokeCon_ブリッジON.bat`（または `pokecon_ctl.py on --idle-minutes 0`）→ 副画面は `pane-open --input-set Switch_No3`
  で開き直す。再起動の前に両画面の Commands が停止していることを `status` で確かめ、再起動したことは報告に書く。
  Switch 本体・ゲームの再起動や設定の変更は、これに含まれない（従来どおりしない）。

## 7. 待ちの間も止まらない・継続中を書く（ユーザー指定 2026-11-04）

- 並べて進めている作業のどちらか片方が止まった（待ち・時間切れ・バックグラウンドへ移った）ときも、
  全体を止めずに、動く方の作業だけを続ける。例: 長い解析やテストの完了を待つ間に、
  先にもらった質問への回答や、待たずにできる調査・修正を進める。
- 出力が出なくなっていても処理が続いている（バックグラウンドのテスト・解析など）ときは、
  返答の最後に「継続中」と書き、何が続いているかを添える。終わったら結果を報告する。

## 8. 修正依頼の台帳と完了条件（ユーザー指定 2026-11-23）

ZA_story・SSR_Story_v3・PokeCon 本体など、PokeCon 関連の修正は `pokecon-fix` スキルの手順で行う。

- 修正の依頼は、作業の前にユーザーの言葉のまま台帳へ登録する。台帳の操作は
  `~/.claude/pokecon_quality/pokecon_fix.py`（`list` / `add` / `check` / `status` / `link`）。
- 完了条件には失敗する流れも入れ、すべて確かめるまで「直った」と言わない。「完了」にするのはユーザーだけ。
- 「直っている？」などの質問には、聞かれたことへ根拠付きで答え、修正や別案へ広げない。
- テストは合否ではなく基準線からの増減で見る（`baseline compare --suite automation|ssr_v3`）。
- 新しく作るファイルは直下に増やさず、用途ごとのフォルダーにまとめる。調査用の一時ファイルはスクラッチパッドに置く。
