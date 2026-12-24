"""번역 문구·성능 접수, 통계, 내리기."""

import hashlib
import json

import pytest

import share
import share_text
import stats
import takedown
from share_policy import ShareRejected, parse_grants
from test_share import Fake, approve, event

A, B, C = "a" * 32, "b" * 32, "c" * 32
GAME = "games/rob-run/game.json"
TEXT = "games/rob-run/text-ko.json"
GRANTS = parse_grants({"grant": [{"user_id": 7, "paths": ["games/rob-run/"], "allow": ["add", "update"]}]})


def block(data):
    return "```json\n" + (data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)) + "\n```"


def pack(*chunks, game="rob-run"):
    raw = [json.dumps(c, ensure_ascii=False) for c in chunks]
    parts = [hashlib.sha256(r.encode()).hexdigest() for r in raw]
    manifest = {"share": 2, "kind": "text", "game_id": game, "lang": "ko", "parts": parts}
    return block(manifest), [block(r) for r in raw]


class TextApi(Fake):
    """댓글을 가진 가짜 저장소."""

    def __init__(self, said=(), files=None):
        files = {GAME: (b"{}", "g")} if files is None else files
        super().__init__({".share/blocked.json": (b'["hunger"]', "b"), **files})
        self.said = list(said)

    def parts(self, number, user_id, approving):
        return self.said

    def seen_base(self, number):
        found = [m for c in self.comments for m in share._BASE.findall(c)]
        return found[-1] if found else None

    def lines(self):
        return json.loads(self.files[TEXT][0])["lines"]


def done(body, user=7, by=None, mark=share.DONE):
    said = {"body": mark, "user": {"id": user if by is None else by}}
    return event(body, user=user, title="[번역] rob-run", action="created", comment=said)


def stored(lines):
    return {GAME: (b"{}", "g"), TEXT: (share_text.dump_file("rob-run", "ko", lines), "t")}


def test_text_waits_then_is_applied_on_approval():
    body, said = pack({A: ["안녕", "h"]}, {B: ["가자", "m"]})
    api = TextApi(said)
    assert share.handle(done(body, user=99), GRANTS, api) == "waiting"
    assert not api.written and "새 줄 2" in api.comments[0] and "안녕" not in api.comments[0]
    ok = approve(body)
    ok["issue"]["title"] = "[번역] rob-run"
    assert share.handle(ok, GRANTS, api) == "applied"
    assert api.lines() == {A: ["안녕", "h"], B: ["가자", "m"]}


def test_granted_text_is_applied_at_once_but_links_wait():
    body, said = pack({A: ["안녕", "h"]})
    api = TextApi(said)
    assert share.handle(done(body), GRANTS, api) == "applied"
    body, said = pack({A: ["여기로 https://example.com", "h"]})
    assert share.handle(done(body), GRANTS, TextApi(said)) == "waiting"


def test_only_the_applicants_end_mark_starts_it():
    body, said = pack({A: ["안녕", "h"]})
    api = TextApi(said)
    assert share.handle(done(body, by=8), GRANTS, api) == "ignored"
    assert share.handle(done(body, mark="다 됐나요?"), GRANTS, api) == "ignored"
    assert share.handle(event(body, title="[번역] rob-run"), GRANTS, api) == "ignored"
    # 다른 종류의 글에 끝 표시를 남겨도 처리하지 않는다
    other = done(body)
    other["issue"]["title"] = "[자료] rob-run"
    assert share.handle(other, GRANTS, api) == "ignored"


def test_changed_or_missing_part_is_rejected():
    body, said = pack({A: ["안녕", "h"]}, {B: ["가자", "m"]})
    for bad in (said[:1], [said[0], said[1].replace("가자", "나가")]):
        assert share.handle(done(body), GRANTS, TextApi(bad)) == "rejected"


def test_blocked_and_unknown_games_are_rejected():
    body, said = pack({A: ["안녕", "h"]})
    assert share.handle(done(body), GRANTS, TextApi(said, {})) == "rejected"
    api = TextApi(said)
    # 처리하는 사이에 내린 게임: 다시 시도할 때 되살리지 않는다
    api.moves = 1
    commit = api.commit

    def racing(*a):
        api.files[".share/blocked.json"] = (b'["rob-run"]', "b2")
        commit(*a)

    api.commit = racing
    assert share.handle(done(body), GRANTS, api) == "rejected" and TEXT not in api.files


def say(body, user=99, at=1, login="someone", kind="User", edited=None):
    who = {"id": user, "login": login, "type": kind}
    return {"body": body, "user": who, "created_at": f"{at:02}", "updated_at": f"{edited or at:02}"}


def test_parts_changed_after_the_review_do_not_count():
    api = share.Api("o/r", "t")
    bot = {"user": 1, "login": share.BOT, "kind": "Bot"}
    rows = [
        say("처음", at=1),
        say("고침", at=2, edited=9),
        say("남의 글", user=5, at=3),
        say(f"<!-- share-sha256:{'0' * 64} -->", at=0),  # 신청자가 흉내 낸 표시
        say(f"접수 <!-- share-base:abc --> <!-- share-sha256:{'1' * 64} -->", at=5, **bot),
        say("검토 뒤 다시 올림", at=6),
    ]
    api._comments = lambda number: rows
    assert api.parts(3, 99, True)[0] == "처음" and "고침" not in api.parts(3, 99, True)
    assert "검토 뒤 다시 올림" not in api.parts(3, 99, True) and "검토 뒤 다시 올림" in api.parts(3, 99, False)
    assert api.marks(3) == ["1" * 64] and api.seen_base(3) == "abc"


def test_replacing_text_that_came_after_the_review_waits_again():
    body, said = pack({A: ["둘째 번역", "h"], B: ["새 줄", "h"]})
    api = TextApi(said)
    assert share.handle(done(body, user=99), GRANTS, api) == "waiting"
    api.files[TEXT] = (share_text.dump_file("rob-run", "ko", {A: ["첫째 번역", "h"]}), "f1")
    ok = approve(body)
    ok["issue"]["title"] = "[번역] rob-run"
    assert share.handle(ok, GRANTS, api) == "waiting" and "바뀌는 줄 1" in api.comments[-1]
    assert api.lines()[A] == ["첫째 번역", "h"]
    # 새 건수를 보고 다시 승인하면 반영한다
    assert share.handle(ok, GRANTS, api) == "applied" and api.lines()[A] == ["둘째 번역", "h"]


def test_a_second_done_mark_does_not_reset_the_review():
    body, said = pack({A: ["둘째 번역", "h"]})
    api = TextApi(said)
    assert share.handle(done(body, user=99), GRANTS, api) == "waiting"
    api.files[TEXT] = (share_text.dump_file("rob-run", "ko", {A: ["첫째 번역", "h"]}), "f1")
    assert share.handle(done(body, user=99), GRANTS, api) == "ignored" and len(api.comments) == 1
    ok = approve(body)
    ok["issue"]["title"] = "[번역] rob-run"
    assert share.handle(ok, GRANTS, api) == "waiting" and api.lines()[A] == ["첫째 번역", "h"]


def test_machine_text_never_replaces_what_is_there():
    old = {A: ["사람 번역", "h"], B: ["기계 번역", "m"]}
    merged, n = share_text.merge(old, {A: ["다른 기계", "m"], B: ["고친 번역", "h"], C: ["새 줄", "m"]})
    assert merged == {A: ["사람 번역", "h"], B: ["고친 번역", "h"], C: ["새 줄", "m"]}
    assert n == {"added": 1, "changed": 1, "same": 0, "kept": 1}
    # 사람이 확인한 같은 번역은 사람 번역으로 올라가고, 그 반대는 없다
    assert share_text.merge({A: ["가", "m"]}, {A: ["가", "h"]})[0] == {A: ["가", "h"]}
    assert share_text.merge({A: ["가", "h"]}, {A: ["가", "m"]})[1]["same"] == 1


def test_icons_and_wide_spaces_are_fine():
    share_text.check_lines({A: ["\ue000 누르기\u00a0\u3000끝\n", "m"]})


def test_lone_surrogates_are_rejected():
    with pytest.raises(ShareRejected):
        share_text.check_lines(json.loads('{"' + A + '": ["안녕\\ud800", "m"]}'))


def test_running_twice_writes_once():
    body, said = pack({A: ["안녕", "h"]})
    api = TextApi(said, stored({A: ["안녕", "h"]}))
    assert share.handle(done(body), GRANTS, api) == "applied" and not api.written


@pytest.mark.parametrize(
    "row",
    [
        {A: ["Hello there", "m"]},
        {A: ["안녕\x07", "m"]},
        {A: ["안녕\u202e", "m"]},
        {A: [r"가 C:\Users\someone\x", "m"]},
        {A: ["가" * 2001, "m"]},
        {A: ["가", "x"]},
        {A: ["가"]},
        {A: [1, "m"]},
        {"XYZ": ["가", "m"]},
        [],
    ],
)
def test_bad_lines_are_rejected(row):
    body, said = pack(row)
    assert share.handle(done(body), GRANTS, TextApi(said)) == "rejected"


@pytest.mark.parametrize("change", [{"lang": "../x"}, {"lang": []}, {"game_id": "../x"}, {"parts": []}, {"parts": ["x"]}, {"extra": 1}])
def test_bad_manifest_is_rejected(change):
    body, _ = pack({A: ["안녕", "h"]})
    with pytest.raises(ShareRejected):
        share_text.parse_manifest(block(json.loads(share_text.inner(body)) | change))


def test_big_files_are_read_from_the_blob():
    api = share.Api("o/r", "t")
    answers = [{"encoding": "none", "content": "", "sha": "s"}, {"encoding": "base64", "content": "6rCA", "sha": "s"}]
    api.call = lambda *a, **k: answers.pop(0)
    assert api.read("x", "h") == ("가".encode(), "s")


PERF = {
    "share": 2,
    "kind": "perf",
    "gpu": "NVIDIA GeForce RTX 4090",
    "vram_gb": 24,
    "ram_gb": 64,
    "app": "0.34.0",
    "rows": [{"model": "gemma4:e4b-it-qat", "use": "screen", "ms": 190, "count": 50}],
}


def test_perf_is_applied_and_replaced_per_pc():
    api = Fake({})
    for ms in (190, 300):
        row = PERF["rows"][0] | {"ms": ms}
        body = block(PERF | {"rows": [row]})
        assert share.handle(event(body, title="[성능] PC"), [], api) == "applied"
    path = "stats/reports/7.json"
    pcs = json.loads(api.files[path][0])["pcs"]
    assert list(api.files) == [path] and len(pcs) == 1 and pcs[0]["rows"][0]["ms"] == 300
    # 값만 바꿔 올려도 한 계정이 차지하는 자리는 늘지 않는다
    for ram in range(1, 20):
        body = block(PERF | {"ram_gb": ram})
        assert share.handle(event(body, title="[성능] PC"), [], api) == "applied"
    assert [p["ram_gb"] for p in json.loads(api.files[path][0])["pcs"]] == [15, 16, 17, 18, 19]


@pytest.mark.parametrize(
    "change",
    [
        {"gpu": "../../x"},
        {"gpu": "NVIDIA [link](x)"},
        {"ram_gb": True},
        {"ram_gb": 0},
        {"app": "1"},
        {"rows": []},
        {"rows": PERF["rows"] * 2},
        {"rows": [PERF["rows"][0] | {"count": 1}]},
        {"rows": [PERF["rows"][0] | {"model": "C:\\Users\\x"}]},
        {"name": "PC이름"},
    ],
)
def test_bad_perf_is_rejected(change):
    assert share.handle(event(block(PERF | change), title="[성능] PC"), [], Fake({})) == "rejected"


def put(root, path, data):
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())


def test_stats_and_takedown(tmp_path):
    for i, ms in enumerate((100, 200, 900)):
        put(tmp_path, f"stats/reports/{i}-x.json", share_text.add_perf(None, PERF | {"rows": [PERF["rows"][0] | {"ms": ms}]}))
    put(tmp_path, GAME, {"game_id": "rob-run", "title": "Rob | [Run]"})
    put(tmp_path, TEXT, share_text.dump_file("rob-run", "ko", {A: ["가", "h"], B: ["나", "m"]}))
    made = stats.build(tmp_path)
    data = json.loads(made["stats/stats.json"])
    assert data["performance"][0]["ms"] == 200 and data["performance"][0]["reports"] == 3
    assert data["games"][0]["lines_ko"] == 2 and data["games"][0]["human_ko"] == 1
    assert r"Rob \| \[Run\]" in made["stats/README.md"].decode()
    for name, raw in stats.changed(tmp_path).items():
        put(tmp_path, name, raw)
    assert stats.changed(tmp_path) == {}

    put(tmp_path, ".share/blocked.json", ["hunger"])
    with pytest.raises(ValueError):
        takedown.takedown(tmp_path, "../x")
    with pytest.raises(ValueError):
        takedown.takedown(tmp_path, "rob-rum")  # 틀린 이름을 내린 것으로 알지 않게
    assert json.loads((tmp_path / ".share/blocked.json").read_text()) == ["hunger"]
    assert takedown.takedown(tmp_path, "rob-run") == 1
    assert not (tmp_path / TEXT).exists() and (tmp_path / GAME).exists()
    assert json.loads((tmp_path / ".share/blocked.json").read_text()) == ["hunger", "rob-run"]
