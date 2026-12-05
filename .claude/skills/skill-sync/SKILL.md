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
フックは次に開いたセッションから効く。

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
cd <対象> && git add .claude/skills && git commit -m "Ciel のスキルを更新"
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

配布のブランチは `claude/SYNC-<YYYYMMDD>`、PR のタイトルは `SYNC: <1行>`（work-style「名前の付け方」）。

## 原則

- **差分がなければ黙る。** 定期実行で毎回報告しない
- **アーカイブ済み・fork・権限のないものには触らない。** 警告も出さない
- **自動でコミットしない。** 何が入れ替わったか分からない状態を作らない
- 一部だけ入れたいときは `--only` を使う。全部入れるのをデフォルトにしない
- Ciel 側を書き換えない。取り込む方向だけ

## 参考

新しいリポジトリへの配り方、テンプレートリポジトリの作り方、
Routine で回すときの注意は `references/distribution.md` を読む。
