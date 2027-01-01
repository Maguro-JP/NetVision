# スキルの見直しの項目

全スキルを、順番に、実物と照らして見直すときの項目です（skill-upkeep の 3）。
目的は、そのスキルを呼んで手順のとおりに動いた AI が、止まる所・間違える所を見つけることです。
親が自分で見るときも、Agent のエージェントに束で渡すときも、同じ項目で見ます。

見直す順は `python3 .claude/skills/skill-master/scripts/skills.py review` が出します。

## 1 本ごとの手順

1. `SKILL.md` を全部読む。`references/` は、SKILL.md が手順の中で指している所だけ読む
2. 手順に出てくる物を、1 つずつ実物と照らす
   - a. ファイルのパス（`.claude/…`、`docs/…`、`scripts/…`、`references/…`、`hooks/…`）が、あるか
   - b. 道具（`scripts/*.py`、`*.sh`）と、SKILL.md に書かれた引数・サブコマンドが、実在するか。読むだけの道具（一覧、`--help`、check、list、who、usage、show、map、find のような物）は、実際に動かして、エラーにならないことと、書いてある形の出力になることを見る。書き込む・送る・消す道具は、動かさずに、引数の定義（argparse）を読む
   - c. フックの名前（`<スキル>/hooks/*`、`.claude/hooks/*`）のファイルがあり、`.claude/settings.json` に登録されているか。別のフックから呼ばれる物は、呼んでいる行を示す
   - d. 「フックが〜する」「〜が止める」「〜が差し戻す」「〜が知らせる」「〜が数える」と書かれた動きを、実装している行（ファイル:行）があるか。そのフックか道具を開いて確かめる。見つからなければ所見にする
   - e. ほかのスキルの名前と、節の名前（`tidy「散らかさない」` のような指し方）の、指している先が実在するか
3. 中身の食い違いを見る
   - f. その SKILL.md の中で、2 つの文が逆のことを言っていないか
   - g. `CLAUDE.md` の「ユーザーの決めたこと」の、このスキルに当たる行と、逆のことを言っていないか（CLAUDE.md が上）
   - h. ほかのスキルと、同じ場面で逆のことを言っていないか（`docs/GUIDELINES.md` の 10 の表に、どちらに従うかが書いてあれば、所見にしない）
4. 古くなった事実を見る
   - i. 下の「今の環境」と合わない手順
   - j. 版や日付の付いた外の事実（Claude Code の版、API、値段）で、手元で確かめられる物は確かめる。確かめられない物は、所見にせず「確かめていない物」に 1 行で書く

a と b のうち、文書に書いたコマンドの引数とパスは、docs-upkeep の `docs_check.py` が、validate と precheck のたびに機械で見ます。
ここでは、機械が見ない所（c〜j と、道具の出力の形）に時間を使います。

## 所見にしない物

- 言い回し、長さ、順番、見出しの付け方、description の書き方（ユーザーが決める物。提案もしない）
- 「こうした方が良い」という改善の案。所見は、実物と合わない・動かない・食い違う、のどれかだけ
- 無理に作った指摘。問題が無ければ「問題なし」と書く
- `lessons/LESSONS.md` と `docs/reports/` の下の、過ぎた日の記録（足すだけの記録なので、古い名前が残っていてよい）

## 所見の書き方

1 本につき、「所見: N 件」と、重い順に 8 件までを書きます。それより多ければ、残りは題だけを 1 行ずつ並べます。

- 重さ: 止まる（手順が先に進めない）、間違える（進めるが違う結果になる）、食い違い（2 つの文が逆）、古い（今の環境と合わない）
- 場所: リポジトリの頭からのパスと行
- 書いてあること: その行から、そのまま写した文
- 実際: 動かしたコマンドと出力の要点か、実装のファイルと行。根拠の無い物は書かない
- 直し方: 置き換える元の行と、先の行。事実の直しだけにする（文を短くしない・言い換えない・並べ替えない）。直し方が 1 つに決まらない物と、ユーザーが決める物（方針、名前、手順の形）は、「要判断」と理由を書く

## 今の環境

見直しの前に、動かして確かめ、この節を書き直します。GitHub への経路は、これまでに何度か入れ替わっています（gh、MCP、gh api）。
確かめるのは、`command -v gh` と `gh --version`、`gh api` の読み取り 1 回、`gh pr list`（断られるか）、`claude --version`、ツールの一覧です。

確かめた日は 2026-12-31 です（クラウドのセッション、Claude Code 2.1.358、gh 2.89.0）。

- `gh api`（REST）は動く。`gh run list` も動く
- `gh pr …`、`gh issue …`、`gh repo view`、`gh search`、`gh release list`、`gh label list` は、`HTTP 403: GitHub GraphQL is not available from Claude Code sessions; use the REST API` で断られる
- 組み込みの GitHub の MCP のツール（PR の作成・マージ・更新・読み取り、Actions の読み取り、Issue へのコメント）は、無い。残っているのは、PR の購読の `subscribe_pr_activity` と `unsubscribe_pr_activity` だけ
- だから、手順は「先に `command -v gh` とツールの一覧を見て、使える経路で送る」形が合っている。片方だけを決め打ちで書いた手順は、所見にする
- PR の作成からマージまでを通した形
  - PR の作成: `gh api repos/<owner>/<repo>/pulls -f title=<題> -f head=<ブランチ> -f base=main -F body=@<ファイル>`
  - PR の本文の更新: `gh api -X PATCH repos/<owner>/<repo>/pulls/<N> -F body=@<ファイル>`
  - マージ: `gh api -X PUT repos/<owner>/<repo>/pulls/<N>/merge -f merge_method=squash -f sha=<head の sha> -f commit_title=<題> -F commit_message=@<ファイル>`
  - チェックの結果: `gh api 'repos/<owner>/<repo>/commits/<sha>/check-runs?per_page=100' --jq '.total_count, (.check_runs[] | [.name, .status, .conclusion] | @tsv)'`
- draft を外す操作（`…/pulls/<N>/ccr/ready_for_review`）、リモートのブランチを消す操作、force push、予約の削除（`delete_trigger`）は、権限の判定に断られた。PR は、draft でなく作っている
- ツールの名前（Skill、Agent、SendMessage のような物）が今あるかは、エージェントからは見えないので、親が見る

## エージェントに束で渡すとき

束の大きさと本数は、エージェントの予算（token-efficiency の `agent_budget.py`）の中で決めます。モデルとエフォートは `.claude/skills/feedback-session/references/models.md` の表の値です。
プロンプトには、この文書の場所と、束のスキルの名前と、出力を書く場所（リポジトリの外。セッションの scratchpad）を書きます。エージェントには、次を守らせます。

- リポジトリのファイルを編集しない。書くのは、出力の場所の下だけ
- git の、木や記録を変える操作（add、commit、checkout、switch、stash、reset、clean、push、fetch）をしない。読む操作（log、show、ls-files、grep、diff）はよい
- `./scripts/validate.sh`、`precheck.py`、テストをまとめて回す道具を動かさない（親が 1 回通す）
- 書き込む・送る・消す・記録を変える道具とコマンドを動かさない。GitHub へは、読み取りだけ
- エージェント、セッション、ルーティンを立てない。質問しない。分からない所は「確かめていない物」に書く
- 往復を増やさない。1 回の Bash に、関係するコマンドをまとめる

## 見直したあと

1. 所見は、直す前に、親が 1 件ずつ実物で確かめる。エージェントの所見にも間違いがある
2. 事実の直し（パス、引数、名前、古い経路）は、その回で直す
3. 方針、名前、手順の形、description は、ユーザーが決める物なので、直さずに、週報の「残した物」に、推す案と一緒に書く
4. コードの不具合は、帳簿に書いて担当を着け、再現のテストを先に書いて直す（bug-first、bug-squad）
5. 同じ種類の所見が 2 本以上のスキルで出たら、機械の検査にする（`docs_check.py`、validate、テスト）
6. `python3 .claude/skills/skill-master/scripts/skills.py review --mark <名前>=<所見の数>` で記録する（`docs/reports/skill-review.md`）
