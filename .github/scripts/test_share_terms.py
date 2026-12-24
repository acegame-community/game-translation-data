"""행사 용어 접수와 내리기."""

import json

import pytest

import share
import share_terms
import takedown_term
from share_policy import parse_grants
from test_share import approve, event
from test_share_text import TextApi, block

PATH = "terms/it.json"
GRANTS = parse_grants({"grant": [{"user_id": 7, "paths": ["terms/"], "allow": ["add", "update"]}]})


def term(src, direct, free="", src_lang="ko", tgt_lang="en"):
    return {"src_lang": src_lang, "src": src, "tgt_lang": tgt_lang, "direct": direct, "free": free}


def body(*rows, field="it", **more):
    return block({"share": 2, "kind": "terms", "field": field, "terms": list(rows), **more})


def stored(*rows):
    return {PATH: (share_terms.dump_file("it", {share_terms.key(r): r for r in rows}), "a1")}


def new(text, user=99):
    return event(text, user=user, title="[용어] IT")


def ok(text):
    e = approve(text)
    e["issue"]["title"] = "[용어] IT"
    return e


def rows(api):
    return json.loads(api.files[PATH][0])["terms"]


def test_terms_wait_and_the_reviewer_sees_what_changes():
    api = TextApi(files=stored(term("배포", "deploy")))
    text = body(term("배 포", "release"), term("장애", "outage"))
    assert share.handle(new(text), GRANTS, api) == "waiting"
    assert "새 용어 1, 바뀌는 용어 1" in api.comments[0] and '"deploy"' in api.comments[0] and '"release"' in api.comments[0]
    assert '"outage"' in api.comments[0], "새 용어의 내용도 보인다"
    assert not api.written
    assert share.handle(ok(text), GRANTS, api) == "applied"
    assert [r["direct"] for r in rows(api)] == ["release", "outage"], "띄어쓰기만 다르면 같은 용어"


def test_first_file_and_granted_user():
    api = TextApi(files={})
    assert share.handle(new(body(term("배포", "deploy")), user=7), GRANTS, api) == "applied"
    assert api.written == [[PATH]] and rows(api) == [term("배포", "deploy")]
    assert share.handle(new(body(term("배포", "deploy")), user=99), GRANTS, api) == "applied", "이미 같은 내용"
    assert len(api.written) == 1


def test_a_grant_for_games_does_not_reach_terms():
    grants = parse_grants({"grant": [{"user_id": 7, "paths": ["games/"], "allow": ["add", "update"]}]})
    api = TextApi(files={})
    assert share.handle(new(body(term("배포", "deploy")), user=7), grants, api) == "waiting"


def test_changes_after_review_are_confirmed_again():
    api, text = TextApi(files=stored(term("배포", "deploy"))), body(term("배포", "release"))
    share.handle(new(text), GRANTS, api)
    api.files[PATH] = (stored(term("배포", "rollout"))[PATH][0], "a2")
    assert share.handle(ok(text), GRANTS, api) == "waiting"
    assert "검토하는 사이" in api.comments[-1] and "rollout" in api.comments[-1] and not api.written
    assert share.handle(ok(text), GRANTS, api) == "applied"


def test_edited_text_is_not_applied():
    api = TextApi(files={})
    share.handle(new(body(term("배포", "deploy"))), GRANTS, api)
    assert share.handle(ok(body(term("배포", "bad"))), GRANTS, api) == "rejected"
    assert not api.written


@pytest.mark.parametrize("text", [
    body(), body(term("배포", "deploy"), field="../x"), body(term("배포", "deploy"), field=["it"]), body(term("배포", "deploy"), extra=1),
    body(term("배포", "deploy"), term("배 포", "x")), body(*[term(f"말{i}", "x") for i in range(201)]),
    body(term("...", "x")), body(term("배포", " ")), body(term("가" * 81, "x")), body(term("배포", "x" * 161)),
    body(term("배포", "x", tgt_lang="")), body(term("배포", "x", src_lang="xx")), body({"src": "배포"}), body(term("배포", 1)),
    body(term("배포", "see https://x.y")), body(term("배포", "a@b.c")), body(term("배포", "<b>")), body(term("배포", "a\nb")),
    body(term("배포", "a`b")), body(term("배포", "a\u200bb")), body(term("배포", "\u202ex")), body(term("배포", "\U000e0041")),
    body(term("\u3164", "x")), body(term("배포", "a\u115fb")), body(term("배포", "a\u2800b")), body(term("배포", "a\ufe0fb")),
    block('{"share":2,"kind":"terms","field":"it","terms":[{"src":"\\ud800","src_lang":"","tgt_lang":"en","direct":"x","free":""}]}'),
])
def test_bad_terms_are_refused(text):
    api = TextApi(files={})
    assert share.handle(new(text, user=7), GRANTS, api) == "rejected"
    assert not api.written and len(api.comments[0]) < 120


def test_long_review_comment_fits_github_and_keeps_our_mark():
    old = [term(f"말{i}", "x" * 160, "y" * 160) for i in range(130)]
    text, api = body(*[term(f"말{i}", "z" * 120, "w" * 120) for i in range(130)]), TextApi(files=stored(*old))
    assert share.handle(new(text), GRANTS, api) == "waiting"
    assert len(api.comments[0]) < 60_000 and "그 밖에" in api.comments[0] and len(api.marks(3)) == 1
    assert share.handle(ok(text), GRANTS, api) == "applied"


def test_same_term_is_judged_like_the_app():
    # 앱 event_shared.rs의 repo_key와 같은 규칙: 띄어쓰기와 대소문자만 무시한다
    for a, b in (("COVID-19", "covid -19"), ("C++", "C ++"), ("ISO 9001:2015", "ISO 9001: 2015")):
        assert share_terms.key(term(a, "x")) == share_terms.key(term(b, "x"))
    assert share_terms.key(term("U.S.", "x")) != share_terms.key(term("US", "x"))


def test_full_field_is_refused(monkeypatch):
    monkeypatch.setattr(share_terms, "MAX_ROWS", 1)
    api = TextApi(files=stored(term("배포", "deploy")))
    assert share.handle(new(body(term("장애", "outage"))), GRANTS, api) == "rejected"


def test_takedown(tmp_path):
    path = tmp_path / PATH
    path.parent.mkdir()
    path.write_bytes(stored(term("배포", "deploy"), term("배포", "デプロイ", tgt_lang="ja"), term("장애", "outage"))[PATH][0])
    for field, src in (("../x", "배포"), ("it", "없는 말"), ("medicine", "배포")):
        with pytest.raises(ValueError):
            takedown_term.takedown(tmp_path, field, src)
    assert takedown_term.takedown(tmp_path, "it", "배 포") == 2
    assert [r["src"] for r in json.loads(path.read_bytes())["terms"]] == ["장애"]
