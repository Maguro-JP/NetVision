"""CSV の式よけ（csvsafe）。先頭の `'` の扱いが往復で崩れないこと。"""

from app.services import csvsafe


def test_many_leading_quotes_do_not_recurse_forever():
    """`'` が大量に並んだ値でも、再帰の上限で落ちない。

    1文字ずつ削る再帰だと、引用符の個数だけ深くなり、既定の上限を
    超えた書き出しが RecursionError で落ちていた。
    """
    value = "'" * 5000 + "=1+1"
    guarded = csvsafe.guard(value)
    assert guarded == "'" + value
    assert csvsafe.unguard(guarded) == value


def test_the_usual_values_stay_as_they_are():
    assert csvsafe.guard("=HYPERLINK(1)") == "'=HYPERLINK(1)"
    assert csvsafe.guard("ふつうの値") == "ふつうの値"
    assert csvsafe.guard(-5) == -5
    assert csvsafe.unguard("'abc") == "'abc"
    assert csvsafe.unguard("''=x") == "'=x"
