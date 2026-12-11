---
name: long-dev
description: 終わりの無い自律開発を定期実行に載せるとき。「ずっと開発を続けて」「長期で回して」「放っておいても良くなるようにして」「継続的に改善して」と言われたとき、/long-dev を打ったときに使う。リポジトリごとに Routine を1つ作り、毎朝その日の報告（日報・週報・月報）を書かせてから auto-dev を起動する。L= と E= は auto-dev にそのまま渡す。自分では開発のサイクルを回さない。サイクルの中身は auto-dev、報告は dev-report、Routine の作り方は scheduler。単発の作業や、今だけ回したいときは auto-dev を直接使う。
---

# 長期開発

long-dev は、auto-dev と報告を毎日起動する Routine を作るスキル。自分ではサイクルを回さない。

| | auto-dev | long-dev |
|---|---|---|
| 役目 | 開発のサイクルを回す | auto-dev と報告を毎日起動する Routine を作る |
| 日報・週報・月報 | 作らない | 毎朝の Routine で書かせる |
| L= と E= | 自分で使う | auto-dev にそのまま渡す |

サイクルの間隔（`L=`）と1日に回す長さ（`E=`）で、リポジトリごとの1日のトークン量を決められる。
検証は手元で行う。PR の出し方と CI の扱いは、リポジトリの区分（公開か非公開か、個人か仕事か）で決まる
（`auto-dev/references/verification.md`）。private の個人のリポジトリでサイクルごとに PR を出すと、Actions の月の枠が数日で尽きる。
長期開発の中身を auto-dev と分けていると、止まる条件や間隔の扱いが二重になり、片方だけ直して食い違う。

## 引数

```
/long-dev L=1h E=8h 優先: 取り込みの精度
```

| 引数 | デフォルト | 意味 |
|---|---|---|
| `L=` | `auto` | auto-dev のサイクルの間隔。`auto` は間を空けずに回す |
| `E=` | `23h` | 1日に回す長さ。翌朝の Routine の前に止まる |
| 残り | なし | auto-dev に渡す優先の指示 |

## 作るもの

リポジトリごとに Routine を1つだけ作る。4つに分けると一覧が埋まって見づらく、
報告と開発の順番もずれる。

- 名前: `long-dev（<リポジトリ>）`
- 時刻: 毎日 09:00 JST（cron `0 0 * * *`）
- 紐づけ先: ユーザーが long-dev を頼んだセッション（そのリポジトリを持つ今のセッション）。新しいセッションに移さない。決め方は `scheduler` の「紐づけ先」

プロンプトの形。

```
<owner/repo> の long-dev。今日の日付（JST）で次を順にやる。常に自律して、常にエージェントを稼働させる。子のセッションは増やさない。
0. 始め: マーカー .claude/quiet を置く（.git/info/exclude に足す）。昨日の作業ブランチ（無ければ main）の先から、今日の作業ブランチ claude/DEV-<YYYYMMDD>（日付は JST）を切って push する。
   .claude/skills/auto-dev/scripts/agents.py plan --skip 改善,開発 の顔ぶれ（バグ探しと、担当の無いバグの担当）を、先に Agent（run_in_background、isolation: worktree）で立てる
1. 報告: 昨日の作業ブランチの上で書く。1日なら dev-report monthly、月曜なら dev-report weekly、それ以外は dev-report daily
2. まとめ: 昨日の作業ブランチに未マージのものがあれば、報告と一緒に 1 本の PR にする。precheck.py が今の HEAD で通り、Actions があれば通った通知を見たら、聞かずに solo-pr-flow でマージする。
   ❓ で聞くのは、方針で auto_merge が false か human_review_required が true のとき、他の人が関わっているときだけ。マージしたら、今日の作業ブランチに main を取り込む（git merge origin/main）
3. 開発: 今日の作業ブランチで auto-dev L=<L> E=<E> <優先の指示>（PR の出し方は区分で決まる）。サイクルごとに agents.py plan の顔ぶれ（バグ探し、未修正のバグ 1 件に 1 本の担当、改善、開発）を立て、親は取りまとめだけをする
月の最初の実行では、報告の前に tidy の「月に 1 回の整理整頓」（.claude/skills/tidy/SKILL.md）を行い、結果を月報に書く。平日だけの Routine なら月の最初の平日。
回っている auto-dev があれば止めて、この指定で回し直す。
会話に出す行は ★ ↩ ❓ ✅ ❌ 🟡 🔵 の7種類だけ（work-style）。長い報告は dev-report のファイルに書き、★ で URL を出す。ツールの間に文を書かない。
```

0 で先にエージェントを立てるのは、報告とまとめ（Actions の完了を待つ）の間も、エージェントが 1 本も動いていない時間を作らないため。
今日の作業ブランチを昨日の先から切るのは、まとめの前でも昨日の作業の上で動けるようにするため。昨日の作業は squash でマージされても、
main を取り込むときに同じ変更どうしで重ならない（3 方向の取り込みは、両側の同じ変更を衝突にしない）。

## 手順

1. Routine の一覧を見る。同じリポジトリの long-dev があれば、作らずにそれを使う
   - 古い形（long-dev と dev-report を別々に4つ）があれば、新しい1つを作ってから古いものを消す
   - 文が古い決まりのままなら、`routine_fix.py` で直します（下の「ルーティンの文が古いとき」）
2. 紐づけ先を決める。今のセッションがそのリポジトリを持つなら今のセッション（`create_trigger` に `persistent_session_id` を付けない）。別のセッションから頼まれたときは、ユーザーがそのリポジトリで使っているセッション。新しいセッションを作るのは、ユーザーのセッションが無いときか、ユーザーが新しいセッションでと言ったときだけ（`scheduler` の「紐づけ先」）。子のセッションを立てて long-dev を移さない
3. Routine を作る
4. 定刻を待たずに、その場で1回起動する（`fire_trigger`）。作っただけで止まると、次の 09:00 JST まで何もしない
5. リポジトリにコミットか報告が増えたのを見てから、「動いた」と言う

## ルーティンの文が古いとき

ルーティンの文は、作ったときの決まりのまま保存される。CLAUDE.md とスキルを直しても文は変わらず、起きるたびに古い文が届く。
文と CLAUDE.md の「ユーザーの決めたこと」が食い違ったら、CLAUDE.md の今の決まりに従う。

- フック `hooks/stale_routine.py` が、届いた文に古い決まりの形を見つけると、当たった項目の今の決まりと、文を直すコマンドを 1 回差し込みます。
  見る項目は、PR とマージの前の確認、白いマーク（4 種類）、エージェントの指示が無いこと。
  文は、一言（UserPromptSubmit）か、通知を読む `ReadNotifications` の結果（PostToolUse）として届くので、両方に登録する
- 自分の会話のルーティンは、文を直します。`python3 .claude/skills/long-dev/scripts/routine_fix.py --last` が、この会話に届いた文の、古い決まりの文だけを
  今のひな形（上の「作るもの」）の文に替えた全文を出すので、それを `update_trigger` の `prompt` に渡します。文をファイルで渡すときは `routine_fix.py <ファイル>` です。
  文を直すのは、そのルーティンが書き込む会話にします（配る側の会話から、配った先のルーティンの文は書き換えません）
  - ユーザーがそのリポジトリ用に書いた行（優先、守ること、検証のコマンド、作業の順）は、1 文字も変えません。ひな形に手で書き直しません
  - 差分は、替えた文（`-` と `+`）、足した行（エージェント）、当てない文（`=`。方針で人の返事が要るときだけ聞く、のように今の決まりを書いている文）、
    直せない文（`!`。1 文の中に古い決まりとそのリポジトリ用の指示が混ざっている文。手で今の決まりに書き直します）で出ます
  - ツールは、もう 1 回かけても同じ結果になることと、直した文に古い形が残らないことを自分で確かめます。終了コードは、直した 0、直せない文が残った 1、確かめに落ちた 2 です
- Stop フック `hooks/stale_routine_gate.py` が、古い文が届いたターンを、文を直さないまま終えるときに 1 回差し戻します（知らせるだけでは、文が直されませんでした）。
  通るのは、`prompt` を渡した `update_trigger` が成功していて、渡した文に古い決まりが残っていないときです。ツールの権限に止められて直せないときは、
  「❌ できない: 理由」を 1 行書きます。人が途中で別の一言を言ったターンは止めません
- フックは、人が書いた一言には反応しない。ユーザーの今の一言が、ルーティンの文より上
- 配った先で別の古い言い方が見つかったら、`hooks/stale_routine.py` の中の表に 1 行足します。古い形は `RULES`、直し方は `FIXES` です（フックとツールが同じ表を読みます）
- フックが実際の起動で動いたかは、状態の置き場（`~/.claude/state/long-dev/trace.jsonl`）で見ます。通知を読むツールの入力を受けるたびに、入力の形だけを 1 行残します。
  Stop の行に届いた文があるのに PostToolUse の行が無ければ、そのツールでは PostToolUse が動いていません（差し戻しは Stop のフックだけで働きます）

## サイクルの中身

auto-dev のまま。止まる条件、判断待ち（`docs/reports/pending.md`）、会話に出すもの、
サイクルの間を空けないことは、すべて auto-dev に書いてある。

long-dev は常に自律して、常にエージェントを稼働させる。サイクルごとに、`.claude/skills/auto-dev/scripts/agents.py plan` の顔ぶれを Agent ツールで立てる
（`.claude/skills/auto-dev/references/agents.md`）。親（ルーティンの紐づけ先のセッション）は取りまとめだけをする。

| 役 | 何をするか |
|---|---|
| バグ探し（サイクルに 1 本） | Actions の main と作業ブランチの最新の結果、テスト一式、code-check、クラッシュの出力、open の Issue、帳簿を見て、見つけたバグを `bugs.py` で帳簿に書く。自分でバグを見つける |
| バグの担当（1 件に 1 本） | 未修正のバグ 1 件に 1 本（bug-squad の `squad.py --prompts`、`--assign`）。致命的は修正版まで出す（bug-first） |
| 改善（サイクルに 1 本） | LESSONS.md の新しい行、いらだちの数、スキルの要請、フックに差し戻された回数から、同じ失敗を繰り返さない直し。自分で改善する |
| 開発（束に 1 本） | `deliverables.md` の先頭の未完成を、独立した作業に分けて並列で（`fanout.py plan --agents`） |

サイクルの中では、エージェントが 1 本も動いていない状態でターンを終えない（サイクルの終わりの片付けを除く）。
Stop フック（`.claude/skills/auto-dev/hooks/agent_gate.py`）が、動いているエージェントが 0 本のまま終えるターンと、担当の無い致命的・重いバグを残して終えるターンを差し戻す。
ほかの AI からの引き継ぎと連絡は、サイクルの最初に親が `python3 .claude/skills/handoff-talk/scripts/talk.py open` と `python3 .claude/skills/handoff-talk/scripts/handoff.py list` で見て、サイクルの終わりに `handoff.py write` で今の状態を残す（handoff-talk。役は `talk.py whoami --role long-dev`）。
open の Issue は、サイクルの最初に親が `python3 .claude/skills/auto-dev/scripts/issues.py list` で読み、読み終えたら `issues.py mark` で記録を残す（auto-dev の「調査」）。
Stop フック（`.claude/skills/auto-dev/hooks/issue_gate.py`）が、読んだ記録が 24 時間より古いまま作業を進めて終えるターンを差し戻す。
エージェントの数は、リポジトリの規模と週の上限で決める。上限で止まったら（rejected）立てずに、親が自分で実装を続ける（待たない）。上限に近いとき（allowed_warning）は本数を絞るが、バグの直しと開発（実装）は続ける。
エージェントはルーティンのセッションの作業ブランチに push し、朝のまとめの PR は 1 本のまま。
子のセッションは立てない。ルーティンの紐づけ先は動かさず、long-dev そのものをエージェントに渡さない。

long-dev の Routine で始まった auto-dev は、`references/principles.md`（プロダクトを
時間とともに良くする原則）を判断の土台に足す。記録はサイクルごとに `docs/knowledge/` に書く。

## 他のスキルとの関係

- サイクルごとの作業: `auto-dev`。原則は `references/principles.md`。エージェントの顔ぶれは `.claude/skills/auto-dev/references/agents.md`
- バグの担当: `bug-squad`。帳簿と修正版: `bug-first`
- 日報・週報・月報: `dev-report`
- 定期実行の設定: `scheduler`
- PR のマージと後片付け: `solo-pr-flow`
