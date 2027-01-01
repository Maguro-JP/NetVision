---
name: skill-sync
description: Ciel のスキルをリポジトリに取り込む・更新するとき。「スキルを入れて」「最新にして」「このリポジトリでも使えるようにして」といった依頼や、スキルが入っていないリポジトリで作業を始めるとき、Ciel を更新したあとに使う。差分があるものだけを入れ替え、同じなら何もせず黙る。アーカイブ済み・fork・自分に書き込み権限が無いリポジトリには入れない。新しいスキルを作る作業には使わない。
---

# Skill Sync

Ciel のスキルと、対象リポジトリの `.claude/skills/` を突き合わせて、差分だけ入れ替える。

**同じなら何もしないし、報告もしない。** 変化がないのに知らせるのは、
定期実行にすると邪魔になるだけ。

## フックと settings.json も入れる

スキルだけ配っても、フックの登録が無いと効かないものがある（token-efficiency のフック、feedback-session の gate.sh）。
`sync.py` は `repo-bootstrap` のひな形を元に、`.claude/hooks/*.sh` の差分と、対象の `settings.json` に無い登録を
一緒に出す。見るのは、ひな形にあるイベントの全部（PreToolUse の確認のゲートと、PostToolUseFailure の知らせも）。
登録を足すのは、そのコマンドが指すファイルが対象にあるものだけ。対象にしかない登録は消さない。
`settings.json` のフックの登録の変更は、開いているセッションにも効く（Claude Code が設定のファイルを見張って読み直す。
公式の文書 https://code.claude.com/docs/en/settings の「When edits take effect」で確かめた。2026-12-12）。
届かないのは、作業のブランチに無いファイルの方で、下のフックが知らせる。

## 作業のブランチが古いことを知らせる

新しいフックと決まりは、作業のブランチがデフォルトのブランチを取り込むまで届かない。デフォルトのブランチに配ってあっても、
前に切った作業のブランチには無いままで、そのセッションは、自分のフックが古いことを知る手段が無かった。
`hooks/stale_branch.py`（SessionStart と UserPromptSubmit）が、1 行で知らせる。

- 見る物は、デフォルトのブランチの側で、共通の祖先からあとに変わった `.claude/skills`・`.claude/hooks`・`.claude/settings.json` のファイルのうち、
  今の HEAD と中身が違う物。1 個でもあれば、何個かと、取り込むコマンド（`git merge origin/<デフォルト>`）を出す。無ければ何も出さない
- デフォルトのブランチは、`origin/HEAD` の指す先。無いリポジトリでは、origin の main、develop、master の順に探す。
  共通の祖先が手元に無いとき（浅い clone）は、違うファイルがあり、デフォルトのブランチの側の最後の変更が新しいときに知らせる
- 取りに行く処理（`git fetch`）は、切り離した別のプロセスで動かして、終わるのを待たない（ユーザーの一言を待たせない）。結果は、次の一言のターンで見る。
  取りに行くのは SessionStart と、UserPromptSubmit の 6 時間に 1 回（私の推測）。1 回は 60 秒で止める（私の推測）。失敗は黙って通す
- 取りに行く先は、自分用の参照（`refs/skill-sync/default`）。`origin/<デフォルト>` と `FETCH_HEAD` は書き換えない
  （同じ時に動いているユーザーや担当の `git pull` と、参照の取り合いをしないため）
- 知らせるのは、SessionStart と、デフォルトのブランチが前に知らせたときから進んだときだけ。同じ文を繰り返さない
- 自分ではマージしない。作業の途中の木を、フックが書き換えない。取り込むのは、知らせを読んだ側
- `SKILL_SYNC_STALE_OFF=1` で止まる。`SKILL_SYNC_STALE_FETCH=0` で、取りに行かずに手元の参照だけで見る。
  間隔は `SKILL_SYNC_STALE_HOURS`、状態の置き場は `SKILL_SYNC_STATE`（デフォルトは `~/.claude/state/skill-sync`）

handoff-talk を配るときは、対象の根の AGENTS.md に、引き継ぎと連絡の入口の節も入れる（`handoff-talk` の `agents_md.py`。同じリポジトリで作業するほかの AI のツールが最初に読むファイル）。マークの付いた節だけを触り、ほかの行は変えない。AGENTS.md が無ければ、その節だけのファイルを作る。

## 入れないリポジトリ

先に確認する。**該当したら何もせずに終わる。**

| # | 条件 | 理由 |
|---|---|---|
| X1 | `archived` が true（アーカイブ済み） | 書き込めない。そもそも触るべきでない |
| X2 | `disabled` が true | 同上 |
| X3 | `fork` が true | 他人のプロジェクトの派生。上流に無関係なものを入れない |
| X4 | 自分に push 権限がない | 入れられない |
| X5 | Ciel 自身 | 元なので同期しない |
| X6 | `.claude/sync-exclude.txt` に名前がある | 明示的に外したもの |

**アーカイブ済みは対象外にするだけで、警告も報告もしない。** 意図してアーカイブしたものに
毎回言及されるのは邪魔なので。一覧に出すときだけ「対象外」と添える。

除外リストは Ciel の `.claude/sync-exclude.txt` に1行1リポジトリで書く。

```
<owner>/<repo-a>
<owner>/<repo-b>
```

## 手順

### 1. Ciel を用意する

```bash
git clone https://github.com/Maguro-JP/Ciel.git   # 初回
git -C Ciel pull                                   # 2回目以降
```

Ciel は public なので認証は要らない。

### 2. 突き合わせる

```bash
Ciel/.claude/skills/skill-sync/scripts/sync.py <対象のパス>
```

差分がなければ何も出さずに終わる（終了コード 0）。
差分があれば一覧を出して 1 を返す。

```
Ciel → <repo> の .claude/skills/（見るだけ）
  入っていない   auto-dev
  Ciel より古い  ci-triage
--apply で Ciel から入れる。
```

### 3. 反映する

```bash
sync.py <対象のパス> --apply
```

CLAUDE.md の「ユーザーの決めたこと」も同じ PR で写す。Ciel の節の行を鍵（先頭の語。無ければ最初のスキルの名前）で突き合わせ、
無い行は節の末尾に足し、文言の変わった行は置き換え、対象にだけある行は触らない（末尾に空行を作らない。precheck の diff --check で落ちる）。

```
Ciel/.claude/skills/skill-sync/scripts/rules_sync.py <対象のパス>          # 足す行と置き換える行を出すだけ
Ciel/.claude/skills/skill-sync/scripts/rules_sync.py <対象のパス> --apply  # 書き換える
```

先頭の語ごと書き換えた決まりは鍵が変わるので、そのままでは対象に古い行が残り、新しい行が末尾に足されて、
逆の決まりが 2 つ並ぶ（古い行に従ったセッションが、直したはずの動きを続ける）。古い鍵と新しい鍵の対応を
`references/retired-rules.txt` に 1 行書けば、古い行は新しい行に替わり、新しい行が既にあれば古い行が消える。
Ciel の決まりの先頭の語を変えたら、同じ PR でこのファイルに足す（`test_rules_sync.py` が Ciel の履歴と突き合わせて、足し忘れを落とす）。

一部だけなら `--only auto-dev,ci-triage`。

`lessons/LESSONS.md` だけは上書きしない。そのリポジトリで起きた失敗の記録なので、
対象側の項目を全部残し、Ciel にしかない項目（見出しで比べる）を上に足す。
対象になければ Ciel のものを置く。Ciel の複製で置き換えると、記録が消える。

足すだけでは、Ciel で直した「次から」が、配った先の同じ見出しの項目に届かない（古い決まりが、セッションの始めに差し込まれ続ける）。
同じ見出しの項目の「次から」が、Ciel が前に配った古い文（`references/retired-lessons.txt`）のままなら、その 1 行だけを Ciel の今の文に替える。
場面・起きたこと・判定の誤りと、そのリポジトリが自分で書いた「次から」には触らない。
Ciel の教訓の「次から」を書き直したら、同じ PR で、書き直す前の文をこのファイルに 1 行足す（`test_sync.py` が Ciel の履歴と突き合わせて、足し忘れを落とす）。

### 4. コミットする

```bash
# CLAUDE.md の無いリポジトリでは、CLAUDE.md を外す（無いパスがあると、git add は何も足さずに止まる）
cd <対象> && git add .claude/skills .claude/hooks .claude/settings.json .agents AGENTS.md CLAUDE.md && git commit -m "Ciel のスキルを更新"
```

**コミットしないと、スマホや Web のセッションには反映されない。**
リモートのセッションはリポジトリを clone し直すので、手元の変更は見えない。

PR にするかは、そのリポジトリの `.claude/policy/<ユーザー名>.json` の方針に従う。
規約が人のレビューを求めているなら PR を出して止まる。

## 報告

**差分があったときだけ、1〜2行。**

```
<repo> に auto-dev と ci-triage を入れました。コミット済み、未 push です。
```

差分がなければ黙る。「最新です」も書かない。

## 定期実行に使うとき

ローカルの cron から叩く形が一番安い。判断が要らないので、
毎回セッションを起動する必要がない。

```bash
#!/bin/sh
# 週1回。差分があるときだけ動く
git -C ~/src/Ciel pull -q
for repo in ~/src/repo-a ~/src/repo-b; do
  ~/src/Ciel/.claude/skills/skill-sync/scripts/sync.py "$repo" --apply >/dev/null || true
done
```

`--apply` はコミットまではしない。コミットと push は人が確認してから行う。

## ブランチと PR の名前

配布のブランチは `claude/SYNC-<YYYYMMDD>`、PR のタイトルは `SYNC: <1行>（<配る元のコミット>）`（work-style「名前の付け方」）。
配る相手とベースは、覚えている一覧を使わず、`scripts/targets.py` で毎回出す（`references/distribution.md` の「配る相手とベース」）。

## 原則

- **差分がなければ黙る。** 定期実行で毎回報告しない
- **アーカイブ済み・fork・権限のないものには触らない。** 警告も出さない
- **自動でコミットしない。** 何が入れ替わったか分からない状態を作らない
- 一部だけ入れたいときは `--only` を使う。全部入れるのをデフォルトにしない
- Ciel 側を書き換えない。取り込む方向だけ

## 参考

新しいリポジトリへの配り方、テンプレートリポジトリの作り方、
Routine で回すときの注意は `references/distribution.md` を読む。

## ほかの AI のツールでも使えるようにする

Claude Code のほかの AI のツール（Codex、Gemini CLI、Copilot など）でも、同じスキルを使えるようにする。`sync.py --apply` が、コピーのあとに `scripts/other_tools.py` を動かす。

- `.agents/skills/<名前>` を、`.claude/skills/<名前>` へのリンクにする。Codex と Gemini CLI は `.agents/skills` を探し、Copilot は `.claude/skills` も読む（公式の文書を 2026-12-12 に読んだ。出典は `other_tools.py` の先頭）。写しは作らない
- `AGENTS.md` に、マークの付いた節を入れる。決まりは `CLAUDE.md` にあること、スキルの置き場、スキルの一覧を書く。スキルを自分で見つけないツールは、ここから読む。マークの外の行は変えない
- そのリポジトリが自分で `.agents/skills` に置いた物（リンクでない物）には触らない
- リンクを作れない所（Windows で、git の `core.symlinks` が false）では、節だけが効く
- フック（検査とゲート）は、Claude Code でしか動かない。ほかのツールは、PR の前に `.claude/skills/verify-before-done/scripts/precheck.py` を自分で動かす
- 手で動かすとき: `python3 .claude/skills/skill-sync/scripts/other_tools.py --apply`（見るだけなら `--apply` を付けない。直す所があれば終了コード 1）
