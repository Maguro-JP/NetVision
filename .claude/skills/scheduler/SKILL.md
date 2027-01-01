---
name: scheduler
description: 定期実行（Routine）を作る・見る・止めるとき。「毎日回して」「毎週月曜に」「毎月1日に」「定期実行して」「スケジュールを止めて」「いつ動くようにした?」「Routine が動かない」と言われたとき、dev-report や long-dev や auto-dev を時刻で起動したいときに使う。Routine はユーザーが使っているセッション（そのリポジトリを持つ今のセッション）に紐づけ、新しいセッションに移さず、1回起動してリポジトリ側の書き込みで確かめる、を守る。どのセッションからでも作れる。cron は UTC で分は 0、間隔指定（*/N）は使わず時刻を列挙する。1時間以内の繰り返しは loop の仕事で、このスキルは使わない。
---

# スケジューリング

時刻で起動するものは Routine（cron）で作る。1時間以内の繰り返しは `loop`。
Routine の1回の起動は1セッション分のトークンを使う。回数は必要最小限にする。

## 作り方（結論）

セッションの中で使える Routine のツール（`create_trigger`）には、リポジトリを渡す引数がない。
公式の作成画面（claude.ai/code/routines、デスクトップの Routines、CLI の `/schedule`）には
リポジトリの欄があるが、クラウドセッションの中からその画面は使えない。
だから、Routine はリポジトリを持つセッションに紐づける。紐づけ先は、ユーザーが使っているセッションにする。

### 紐づけ先

ユーザーは自分のセッションで様子を見て、そこで指示を出す。紐づけを新しいセッションに移すと、開発は見えない所で進み、
元のセッションには何も起きず、一覧にはセッションが増える。上から順に当てはめる。

| 場面 | 紐づけ先 | 呼び方 |
|---|---|---|
| 今のセッションが対象リポジトリを持つ（そのリポジトリのセッションで頼まれた） | 今のセッション | `create_trigger` に `persistent_session_id` も `create_new_session_on_fire` も付けない。付けなければ今のセッションに紐づく |
| 別のセッションから頼まれ、ユーザーがそのリポジトリで使っているセッションがある（人が開いた、`parent_session_id` の無いもの） | そのセッション | `persistent_session_id` にその session_id。2 つ以上あって決められないときは、作らずに ❓ で 1 行聞く |
| ユーザーのセッションが無い、またはユーザーが新しいセッションでと言った | リポジトリを渡して作ったセッション | 下の 1〜4。返答に `🔵 紐づけ: 新しいセッション（ユーザーの指示）` か `🔵 紐づけ: 新しいセッション（ユーザーのセッションが無い）` を 1 行書く |

- 既にある Routine の紐づけ先を、頼まれずに別のセッションに作り直さない。`update_trigger` では紐づけ先を変えられないので、移すには作り直しになる。作り直すのは、ユーザーが移すと言ったときだけ
- AI が親から分けて作った子のセッション（feedback-session）では、Routine を作らない。子は終わると消され、紐づけが宙に浮く
- Stop フック（`hooks/binding_gate.py`）が、継続開発（long-dev、auto-dev）の Routine を今作ったセッションに紐づけたターンと、実行のたびに新しいセッションを作る形にしたターンと、子のセッションで作ったターンを止める

### 新しいセッションを紐づけ先にするとき

上の表の 3 行目のときだけ、次の順で作る。1 行目と 2 行目のときは 1 を飛ばし、2 から行う。

1. `create_session` に `source_url`（対象リポジトリの URL）と、元のセッションの設定（`get_session` で取った自分の `permission_mode` をそのまま）、`model` と `effort`（`.claude/skills/feedback-session/references/models.md` の表の値）、`tags`（`ciel:<skill>:<repo>`。消すときの目印）を渡してセッションを作る。返答の `session_context.sources` にそのリポジトリが入っていることを見る。作ったら 🔵 で 1 行知らせ、上げるかはユーザーが決める（feedback-session の表）
2. `create_trigger` に cron とプロンプトを渡す。紐づけ先は上の表のとおり（今のセッションなら `persistent_session_id` を付けない。ユーザーの別のセッションか 1 で作ったセッションなら、その session_id を `persistent_session_id` に）。`create_new_session_on_fire` は使わない
3. `fire_trigger` で1回起動する
4. `scripts/check.sh <owner/repo> <ブランチの一部>` でリポジトリ側にブランチかコミットが増えるのを待つ。増えたら「動く」。増えなければ Routine を無効にして原因を見る

この順で 2026-09-24 に実験用のリポジトリで確かめた。起動してから約30秒で `claude/routine-check` に
コミットが入った。作った側のセッション（Ciel を開いていた）とは別のリポジトリでも通る。

```
# 今のセッションに紐づける（そのリポジトリのセッションで頼まれたとき）
create_trigger(name, prompt, cron_expression, initiation="human_request")
fire_trigger(trigger_id)
.claude/skills/scheduler/scripts/check.sh <owner>/<repo> <branch-part>

# 新しいセッションを紐づけ先にする（ユーザーのセッションが無いとき、ユーザーが新しいセッションでと言ったとき）
create_session(title, source_url="https://github.com/<owner>/<repo>", model=<models.md の表の model>, effort=<models.md の表のエフォート>, permission_mode=<元のセッションの permission_mode>, tags=["ciel:<skill>:<repo>"])
create_trigger(name, prompt, cron_expression, persistent_session_id=<session_id>, initiation="human_request")
fire_trigger(trigger_id)
.claude/skills/scheduler/scripts/check.sh <owner>/<repo> <branch-part>
```

`connectors` 引数はこの組織では使えない（エラーになる）。渡さない。

## なぜこうするか

| 起動のし方 | 起動した環境 | 結果 |
|---|---|---|
| `create_new_session_on_fire` | `sources: []`、`mcp_servers: []` | リポジトリ無し。clone も push もできず、承認待ちか無言で終わる。status は緑のまま |
| `persistent_session_id` にリポジトリ無しのセッション | 作った側のリポジトリ | 対象と違うリポジトリで動く |
| `persistent_session_id` にリポジトリを渡して作ったセッション | 対象リポジトリ、auto | clone、変更、commit、push、PR 作成、マージまで通った（起動してから5分） |
| 同上を約20時間放置したあと、定刻（cron）で起動する | 対象リポジトリ、auto | 09:04 JST に実行されて日報の PR #39 を作りマージし、10:03 JST に long-dev が再開した（2026-09-25） |

紐づけ先のセッションをアーカイブすると、Routine は止まらず、次に実行されるときに黙って
新しい空のセッション（リポジトリ無し）に紐づけ直される。仕事はせず、status は緑のまま。
2026-09-24 に実験用のリポジトリで確かめた。だから紐づけ先のセッションは消してはいけない。
セッションの寿命に依存したくないなら、画面（claude.ai/code/routines）からリポジトリを
選んで作る。それが公式の形で、毎回新しい clone で始まる。

status が緑でも仕事をしたとは限らない。このアカウントの「動いているように見えた」Routine
2つは、9時間走って1つもコミットを残していなかった。
動いたかはリポジトリ側で見る。

## 決まり

| 決まり | 理由 |
|---|---|
| cron は UTC で書く。JST から 9 時間引く | `CRON_TZ=` を付けない cron は、UTC で評価される。日付をまたぐなら曜日と日もずらす（頭に `CRON_TZ=Asia/Tokyo` を付けると、日本時間のまま書ける。2027-01-02 に、create_trigger の定義と、有効なルーティンの次の実行の時刻で確かめた） |
| 分は必ず 0 | 切りの悪い時刻に実行しない。`*/N` はこの環境では作成時刻に固定されるので使わない |
| 複数回なら時刻を列挙する | `0 0,6,12 * * *` と書く。`0 */6 * * *` は使わない |
| プロンプトにリポジトリ名、スキル名、引数を必ず入れる | 圧縮で前の文脈が薄れる。プロンプトだけで何をするか分かるようにする |
| 名前は「スキル名 引数（リポジトリ）」にする | 一覧で何が動くか分かる。例: `long-dev（<repo>）` |
| 1リポジトリに1セッション | 同じリポジトリの Routine は同じセッションに紐づける。同じリポジトリで2つのセッションが同時に push しない。そのセッションは、ユーザーが使っているセッション |
| 消さずに無効にする | 再開が楽で、履歴も残る。ただしリポジトリ無しで作った古いものは、動く見込みがないので無効にしてから作り直す |

JST と UTC の対応。

| JST | UTC |
|---|---|
| 09:00 | `0 0` |
| 10:00 | `0 1` |
| 12:00 | `0 3` |
| 21:00 | `0 12` |
| 00:00 | `0 15`（前日） |

## 手順

### 作る

1. 何を、どの周期で、何時（JST）に起動するかを1行で確かめる
2. 一覧を見て、同じ仕事の Routine がないか見る。あれば `persistent_session_id` の先を `get_session` で見て、`session_context.sources` に対象リポジトリがあるかで判定する。あるならそのまま使う。ない（`create_new_session_on_fire` のもの、別のリポジトリのセッション）なら無効にして作り直す
   紐づけ先は「紐づけ先」の表で決める。今のセッションか、ユーザーがそのリポジトリで使っているセッションがあれば、新しく作らずそれに紐づける。1リポジトリに1セッション
3. cron に直す。UTC、分は 0、列挙
4. プロンプトを書く。対象リポジトリ（owner/repo）、スキル名、引数、止まる条件
5. 「作り方」の 1〜4 を行う（1 は、新しいセッションを紐づけ先にするときだけ）。4 の結果（ブランチかコミット）を貼る
6. 一覧を見て、cron と次回の時刻が意図どおりか確かめる

### 見る

一覧を出し、名前・cron・有効か・次回・前回の結果・紐づけ先を並べる。
前回が失敗なら、その Routine は仕事をしていない。原因を見る。
前回が成功でも「実行された」という意味しかない。仕事ができたかはリポジトリ側で見る。

### 止める

無効にする。消さない。

### 掃除する

`send_later` の1回きりの確認は、実行されたあとも Routine の一覧に残る（`ended_reason: run_once_fired`）。
1時間おきの確認を1日続けると24件残る。2026-09-24 に数えたら 218 件中 195 件がこれだった。
一覧を見るときに（`list_triggers` に `include_completed: true` を付ける。付けないと実行済みの1回きりのものは出ない）`run_once_fired` のものと、無効にした作り直し前のものは消す。
消す前に、有効な Routine と、これから実行される1回きりのものは残す。

### 実行された側でやること

Routine で始まったセッションは、最初に `git remote -v` を出す。
対象リポジトリがなければ、作業に入らず1行で止まる。

```
このセッションに <owner/repo> が無い。Routine の紐づけ先が違う。scheduler で作り直す
```

30分かけてから同じことを言わない。

## 定型

| 名前 | cron（UTC） | プロンプト |
|---|---|---|
| `long-dev` | `0 0 * * *` | 形は `long-dev` の「作るもの」。始め（エージェントを立てる）→ 報告（日付で日報・週報・月報）→ まとめ（聞かずに PR とマージ）→ `auto-dev L= E=` |
| `auto-dev 朝夕` | `0 0,9 * * *` | <owner/repo> で auto-dev E=1h を実行する。優先: <指示>。サイクルごとに agents.py plan の顔ぶれを Agent ツールで立て、子のセッションは増やさない |

報告と開発は long-dev の1つの Routine にまとめる。4つに分けると一覧が埋まり、順番もずれる。
long-dev と auto-dev の Routine の文が古い決まりのまま残っていたら、その Routine が書き込む会話で、`.claude/skills/long-dev/scripts/routine_fix.py` が出す全文を `update_trigger` の `prompt` に渡して直します
（`long-dev` の「ルーティンの文が古いとき」）。足す 1 行は上の定型の文と同じにしてあるので、定型を変えたら `.claude/skills/long-dev/hooks/stale_routine.py` の表も合わせます。

配布用の private リポジトリの配布は Actions の schedule で、Routine ではない。土曜 09:00 JST。

## 費用

| 周期 | 月の起動回数 |
|---|---|
| long-dev | 約30。報告のあと auto-dev が E= の長さだけ回る。L= でサイクルの間を空ければ減る |
| 朝夕 | 約60 |

変更不要の日は調査だけで終わるので軽いが、ゼロではない。
Actions は PR を作った日だけ走る。private リポジトリは分数が課金される。

## やらないこと

- `create_new_session_on_fire` で作ること。空の環境になる
- 1時間以内の繰り返しを Routine にすること。`loop` を使う
- 「とりあえず毎時」で作ること。回数は仕事の周期に合わせる
- 同じ仕事の Routine を二重に作ること。作る前に一覧を見る
- 実行されたあとの1回きりの確認を消さずに溜めること
- 「動く」と言う前にリポジトリ側を見ないこと

## 他のスキルとの関係

- 日報・週報・月報: `dev-report`
- 終わりのない自律開発: `long-dev`
- サイクルごとの作業: `auto-dev`
- 1時間以内の繰り返し: `loop`
