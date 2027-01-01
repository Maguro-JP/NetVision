---
name: actions-watch
description: GitHub Actions の通知を必ず受け取り、終わる前に確認を出さず、終わったら必ず結果を書くためのもの。PR を作った直後、PR のブランチに push した直後、Actions の通知（check_suite、workflow_run）を受けたとき、「通知を受け取れ」「Actions を見て」「終わってないのに聞くな」「終わったのに見てない」と言われたときに使う。PR を作ったら subscribe_pr_activity で購読し、完了の通知が来るまでマージせず、来たら、通ったら ✅、落ちたら ❌ で結果を 1 行書いて、通ったら聞かずにマージ（方針で人のレビューが要るときだけ PR の番号と結果を添えてマージの ❓）、落ちたら ci-triage に進む。Stop フックと PreToolUse フックが順番を止め、UserPromptSubmit フックが通知のターンに何をするかを差し込む。落ちた原因の特定は ci-triage、PR の作り方とマージの手順は solo-pr-flow。
---

# GitHub Actions の通知を受け取る

ユーザーが決めたこと。GitHub Actions は必ず通知させ、通知を受け取る。終わっていないのに確認することも、終わっているのに確認しないことも無くす。

## 2 つの取り違え

| 取り違え | 何が起きるか | 守り |
|---|---|---|
| 終わっていないのに確認する | Actions が動いている最中にマージする（または、方針で聞くときにマージの ❓ を出す）と、そのあとに落ちる | マージ（方針で聞くときは ❓）は、その PR の完了の通知（check_suite.completed）が来てから。❓ は PR の番号と結果を添えて出す。フックが止める |
| 終わっているのに確認しない | 通知が来ても読まず、結果を書かず、ユーザーが自分で見に行く | 通知のターンは、先に ReadNotifications、通ったら ✅、落ちたら ❌ で結果を 1 行、通ったら聞かずにマージ（方針で要るときだけ ❓）、落ちたら ci-triage。Stop フックが結果の行を求める |

## 手順

1. PR を作ったら、同じターンで `subscribe_pr_activity`（owner、repo、PR の番号）を呼ぶ。呼ばずにターンを終えると Stop フックが止める
2. PR のブランチに push したら、前の通知は古い。次の完了の通知を待つ（push のあとのマージと ❓ は止まる）
3. 待つ間は sleep も polling もしない。別の仕事をするか、🔵 1 行でターンを終える（background-first）
4. 通知が来たら（`queued-remote-notifications` の知らせ、または webhook の文）、ReadNotifications で読む。bot のコメント（vercel など）は読んだだけで何も出さない
5. 完了の通知なら、`✅ Actions: PR #N は通りました（<sha の先頭 7 桁>）` を 1 行。そのあとは聞かずにマージする。方針（`auto_merge` が false、`human_review_required` が true）や他の人の関わりで許可が要るときだけ `❓ <リポジトリ>: PR #N をマージしてよいですか（Actions 通過）` を 1 行
6. 落ちた通知なら、`❌ Actions: PR #N は落ちました` を 1 行書き、ci-triage で原因を特定して直し、push して次の通知を待つ。マージも ❓ もしない
   取り消された実行（conclusion が cancelled）は、失敗ではない。`❌ Actions: PR #N の実行は取り消されました` を 1 行書き、同じ PR のより新しい実行があるかを見る。あればその完了の通知を待ち、無ければ実行し直す（ci-triage の「cancelled を失敗として報告しない」）。マージはしない。
7. workflow の無いリポジトリは通知が来ない。マージの前に `gh api repos/<owner>/<repo>/commits/<head の sha>/check-runs` を `--jq` なしで読み（`--jq .total_count` でもよい）、0 件か全部 success・skipped なら、マージに `-f sha=<その sha>` を付けて呼ぶ。check が多いと出力が長く、記録に一部しか残らないので、`gh api 'repos/<owner>/<repo>/commits/<head の sha>/check-runs?per_page=100' --jq '.total_count, (.check_runs[] | [.name, .status, .conclusion] | @tsv)'` だけを、パイプもほかのコマンドも付けずに動かして読む（総数と行の数が合い、全部 success・skipped なら通る）。フックはこの結果を見て通す（同じターンで読んだ結果も見える）。作成や push の直後の 0 件は、workflow がまだ check を作っていないだけのことがあるので、`.github/workflows/` の起動条件も見てから決める。PR の番号と「Actions は無い」を書いた ❓ か 🔵 の行でも通るが、マージの呼び出しより前に書き終えた自分の文の行だけを数える
8. 方針で人の返事が要るリポジトリ（`auto_merge` が false か `human_review_required` が true）では、gh api のマージも、最後の人の発言がそのマージを認めていなければ `ci_merge_gate.py` が止める。認める形は、発言にその PR の番号とマージの語がある、直前の ❓（マージの語と番号を書いた行）への返事である、聞かずにと言っている、の 3 つで、断りの語があれば認めない。方針は、作業の木の origin がそのリポジトリならその木の、違えば親のディレクトリの直下の clone の `.claude/policy/*.json` を読み、人の返事を求める物が 1 つでもあれば聞く
9. gh api の PR の作成とマージは、出す先頭（作成はブランチの先頭、マージは `-f sha=` の先頭。書いていなければ、根拠にした通知の先頭か、記録の中で読んだ PR の先頭）で precheck が通った記録が無ければ `ci_merge_gate.py` が止める。PR を作ったあとにコミットを足したら、その先頭で precheck.py を動かしてからマージする。人がその PR のマージを言っているときは止めない。落ちた記録を知って出すときは、コマンドの末尾に `# precheck <通った数>/<全部の数>`（記録と同じ数）を書けば止めない。そのときは、返答の最後に `❌ precheck: <リポジトリの名前> は N/M（落ちた段と理由）` を 1 行書く（書かなければ `ci_gate.py` が差し戻す）。ツールを呼ぶ前に書いた行は、会話の記録に印の無い要約で残り、フックからは読めないので、通す条件にしていない。手元にそのリポジトリの木が無いときは、判定できないので止めない
   手元の端末の形（`gh pr merge <番号>`）と、マージの予約（`gh pr merge <番号> --auto`、`gh api` の `pulls/<番号>/ccr/auto_merge`）も、マージと同じに判定する。`gh pr merge` は、PR の番号をそのまま書く（番号を書かない形、ブランチの名前、変数は、どの PR か読めないので止まる）。先頭は `--match-head-commit <sha>` で書け、リポジトリは、`-R` が無ければ、今の木の origin で決まる
10. マージしたら `unsubscribe_pr_activity` で購読を外す（solo-pr-flow の後片付け）

## フック

| フック | いつ | 何をするか | 止めるか |
|---|---|---|---|
| `hooks/ci_prompt.py` | UserPromptSubmit | 通知のターンに、何をするか（ReadNotifications、✅ か ❌、❓、ci-triage、待つ）を 1 行差し込む | 止めない |
| `hooks/ci_gate.py` | Stop | PR を作ったのに購読していない、Actions が終わっていないのにマージの ❓、通知を受けたのに結果を書いていない、落ちた precheck を数を書いて出したのに ❌ の行を書いていない、の 4 つを見る | 止める（足りない 1 行だけを求める） |
| `hooks/ci_merge_gate.py` | PreToolUse（merge_pull_request、gh api の PR の作成とマージとマージの予約、gh pr merge） | その PR の完了して通った通知が記録に無ければマージしない。通知のあとに push していても止める（gh api のマージで、結果に `"merged": true` の無い物は、push に数えない）。Actions の無いリポジトリは、記録の中の head の check-runs の結果（0 件か全部 success・skipped）か、「Actions は無い」の行で通す。gh api の PR の作成とマージは、出す先頭で precheck が通った記録が無ければ止め、方針で人の返事が要るリポジトリのマージは、人の発言がそのマージを認めていなければ止める。通った通知の先頭が、マージに付けた先頭（`-f sha=`）と違うときは、その通知を根拠にしない。push やほかの書き込みを、同じコマンドの中でマージの前に並べた形と、行き先からリポジトリと番号を読めないマージ（`{owner}/{repo}` や変数）は止める。行き先を引用した形と `-XPUT` も、マージとして見る | 止める |

通知の読み方は `scripts/ci_state.py`（会話の記録から kind、head_sha、pr、conclusion を拾い、PR ごとの最後の状態を出す）。
その PR への、結果がまだ無いマージの呼び出しは、通知のあとの push に数えない。マージの前のフックが判定している最中の呼び出し自身が、記録に入っていることがあるため。
Actions が無いことは、書いた文より、記録の中のツールの結果（check-runs）で見る。文の行は、マージの前の返答で書いていなければ記録に無い。ツールの結果の中の文は数えない。差し戻しの文に同じ語が入り、それを読むと、止めたマージが 2 回目に必ず通るため。
`ACTIONS_WATCH_OFF=1` で 3 つとも止まる（ユーザーが自分の手で入れる）。

## 使わないとき

- 落ちた原因の特定と直し方（ci-triage）
- PR を作る前の確認、マージの手順、後片付け（solo-pr-flow。ここは順番だけを守る）
- 自分の手元のテスト（code-check、verify-before-done）

## スクリプト

| 何 | すること |
|---|---|
| `scripts/ci_state.py <transcript.jsonl> [--pr Owner/Repo#N]` | 記録から Actions の通知を一覧にし、PR ごとの最後の状態（通った・落ちた・動いている、そのあとの push の有無）を出す |
| `scripts/test_ci_state.py` | 作った記録で、読み取りと 3 つのフックの判定を確かめる |

## 他のスキルとの関係

- PR の流れ全体: `solo-pr-flow`（precheck → 作る → 購読 → 通知 → マージ → 後片付け。方針で要るときだけ ❓ が入る）
- 落ちたとき: `ci-triage`
- 待ち方: `background-first`（sleep と polling をしない）
- 通知の文の形は GitHub の webhook（check_suite、workflow_run、check_run）。クラウドのセッションに `<wake reason="external-event">` で届く
