# AI 共同開発スタジオ（AiCollabStudio）

生成 AI と共同で Commands を直すための補助アプリ。DevStudio とは別。
録画を「場面」に分けて、既存の処理で済みそうか（緑）・要確認（黄）・不明（赤）を一覧にし、
分からない場面だけに人（回答・録画）と AI（方針・関数化）の手間を集める。
PokeCon 本体・Camera・Serial は読み込まない（録画と実行データを読むだけ）。

設計: `SerialController/Commands/PythonCommands/SSR/SSR3_Story_v2/docs/AI_COLLAB_STUDIO_DESIGN_20261107.md`

## 起動

- GUI: `StartAiCollabStudio.cmd`（引数で作業フォルダー。無ければ `settings.json` の `default_workspace`）
- CLI（AI 用）: `..\.venv314\Scripts\python.exe aicollab.py report`

## 作業フォルダー

| ファイル | 内容 |
| --- | --- |
| `collab.json` | 差し込み（`plugin.path` / `plugin.class`）、試行の上限 `attempt_limit`（既定 3） |
| `coverage.json` | 場面・小区間・予測。`aicollab.py build` で差し込みが作り直す（前の版は `coverage.prev.json`） |
| `workbook.json` | 場面ごとの状態・方針・メモ・質問・試行。場面の安定キー（境のオートセーブのキーなど）で結びつくので、`build` し直しても残る |
| `packets/` | AI に渡すコマ（`frames`） |

状態: 未分析 → 方針あり → 実装済み → オフライン確認 → 実機1回 → 実機安定／要ユーザー録画。
AI の試行が続けて上限回失敗すると、自動で「要ユーザー録画」になる。

## GUI

- 左: 場面一覧（色・状態・章・文字で絞り込み）。J / K で、絞り込みに合う次・前の場面へ。
- 中: 動画（その場面の区間。最初の黄・赤の小区間から出す）と、小区間の帯（クリックでその時刻へ）。Space で再生・停止。
- 右: 概要（小区間・やり直しの起点・実行データの行）、方針・メモ（状態と方針の保存）、質問（AI の質問への回答）、試行。
- AI が CLI で書き換えると、2 秒以内に読み直す。方針の編集中は上書きしない。

## CLI（AI はこれで 1 場面ずつ読む）

```
python aicollab.py report                                  # 色×状態の数・要ユーザー録画・未回答の質問
python aicollab.py next --colors red,yellow --status 未分析  # 次の対象を表示（--after S010 / --reverse）
python aicollab.py show S123
python aicollab.py frames S123 --n 6                       # 640 幅の JPEG を書き出してパスを出す
python aicollab.py set S123 --status 方針あり --policy "…"
python aicollab.py note S123 "…"
python aicollab.py ask S123 "…" --frame 2104.5
python aicollab.py answer S123 q1 "…"
python aicollab.py attempt S123 --result fail --note "…"
python aicollab.py build
python aicollab.py patch-add S123 <操作記録のフォルダー> [--base 始め,終わり] [--patch 始め,終わり]
python aicollab.py patch-list [S123]
python aicollab.py patch-range p1 --patch 1.2,30.5        # 区間を直す（再生確認はやり直し）
python aicollab.py replay p1 --times 3 --pane main        # 実機で再生確認（下）
```

## 差し替え録画と再生確認（段階 2b）

1. 場面の起点（手動セーブ）から、PokeCon の「操作記録→Commands」で録って「完了・結合」する。録り方は「プログラムがやるやり方」
   （固定の起点から、壁へ押し付ける・電波の姿では ZR を押したまま・画面を見て直さない。終点も固定の状態）。
2. GUI の「差し替え」タブで「操作記録を取り込む…」（または `aicollab.py patch-add S123 <フォルダー>`）。
3. 元の区間（左の動画）と差し替えの区間（タブの動画）の始め・終わりを「＝いま」で合わせ、「並べて再生」で見比べる。
4. 「再生確認を始める」（または `aicollab.py replay p1 --times 3 --pane main`）。1 回ごとに:
   起点の読み込み（差し込みの `load_checkpoint`。SSR3 は `tools/live/loadman_main.sh`／`loadman.sh`）→ 依頼 `replay/request.json` を書く →
   ブリッジで PokeCon の Command `AiCollab_ReplayPatch`（`SerialController/Commands/PythonCommands/AiCollab/ReplayPatch.py`）を開始 →
   結果 `packets/replays/<差し替え>/<依頼>/result.json` を待つ。
5. Command は送る前に今の画面と差し替えの始めのコマを比べ（上画面・一致 0.8 以上）、合わなければ何も押さずにやめる。
   入力は録った時刻どおりに「全部離してから今の状態」を 1 パケットずつ送る（HOME / CAPTURE は送らない）。最後にニュートラルにして、
   終わりのコマと 5 秒まで比べる。
6. 続けて 3 回通ったら、差し替えを「採用」にし、場面を「実機安定」にする（`composition.json`。元録画は書き換えない）。
   失敗は場面の試行に入るので、3 回続けて失敗すると「要ユーザー録画」になる。

- 最初に使うときは、PokeCon が Command を読み込んでいなければ `reload` する（`replay` が自動で行う）。Command 実行中は始めない。
- 2 台で同時に再生確認しない（依頼ファイルは 1 つ）。
- **実機ではまだ確かめていない**（2026-11-07 時点。偽のキー・カメラ・ブリッジでのテストだけ）。

## 差し込み

`plugin_api.GamePlugin` を継承し、`build_coverage`（必須）・`scene_frame_times`・`related_rows`・`checkpoint`・`load_checkpoint`・`compare_region`・`video_time` を必要に応じて上書きする。
SSR3（v2）は `SSR3_Story_v2/collab_plugin.py`（比べる範囲は上画面 `[276, 0, 1004, 546]`）。

## テスト

```
..\.venv314\Scripts\python.exe -B -m unittest discover -s tests -p "test_*.py"
```

## 未実装（段階 2c）

失敗パケット（v2 の実行器側）、無人反復（場面ごとの実行）、実行ログからの状態の自動更新、採用した差し替えの動画の結合。
