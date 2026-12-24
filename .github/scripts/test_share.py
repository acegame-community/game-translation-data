"""접수 글 처리: 바로 반영, 검토 대기, 승인, 거절."""

import json

import pytest

import share
from share_policy import parse_grants

PATH = "games/hunger/detect.json"
GRANTS = parse_grants({"grant": [{"user_id": 7, "paths": ["games/hunger/"], "allow": ["update"]}]})


def content(*builds, game="hunger"):
    row = {"verdict": "partial", "compression": [], "anticheat": []}
    return {"schema": 1, "game_id": game, "results": [{"build": b, **row} for b in builds]}


def text(*files):
    rows = [{"path": p, "base_sha": s, "content": c} for p, s, c in files]
    return "```json\n" + json.dumps({"share": 1, "files": rows}, ensure_ascii=False) + "\n```"


class Fake:
    def __init__(self, files=None, approvers=("boss",)):
        self.files = files if files is not None else {PATH: (json.dumps(content("1")).encode(), "s1")}
        self.approvers, self.comments, self.labels, self.closed, self.written = approvers, [], [], None, []
        self.was_edited, self.moves = False, 0

    def head(self):
        return "h"

    def read(self, path, head):
        return self.files.get(path)

    def commit(self, head, files, message):
        if self.moves:
            self.moves -= 1
            raise share.Moved
        self.written.append([p for p, _ in files])
        for p, d in files:
            self.files[p] = (d, "new")

    def edited(self, number):
        return self.was_edited

    def can_approve(self, login):
        return login in self.approvers

    def marks(self, number):
        return [m for c in self.comments for m in share._MARK.findall(c)]

    def comment(self, number, body):
        self.comments.append(body)

    def label(self, number, name):
        self.labels.append(name)

    def close(self, number, done):
        self.closed = done


def event(body, user=7, title="[자료] hunger", action="opened", **more):
    issue = {"title": title, "state": "open", "number": 3, "body": body, "user": {"id": user}}
    return {"action": action, "issue": issue, **more}


def approve(body, by="boss", label="승인", user=99):
    return event(body, user=user, action="labeled", label={"name": label}, sender={"login": by})


def test_granted_update_is_applied_at_once():
    api = Fake()
    assert share.handle(event(text((PATH, "s1", content("1", "2")))), GRANTS, api) == "applied"
    assert api.written == [[PATH]] and api.closed is True


def test_other_user_waits_until_approved():
    api, body = Fake(), text((PATH, "s1", content("1", "2")))
    assert share.handle(event(body, user=99), GRANTS, api) == "waiting"
    assert api.written == [] and api.labels == ["검토 대기"]
    assert share.handle(approve(body, by="stranger"), GRANTS, api) == "ignored"
    assert share.handle(approve(body, label="other"), GRANTS, api) == "ignored"
    assert api.written == []
    assert share.handle(approve(body), GRANTS, api) == "applied"
    assert api.written == [[PATH]]


def test_editing_after_submission_blocks_approval():
    api = Fake()
    share.handle(event(text((PATH, "s1", content("1", "2"))), user=99), GRANTS, api)
    assert share.handle(approve(text((PATH, "s1", content("1", "9")))), GRANTS, api) == "rejected"
    assert api.written == []


def test_approval_without_our_record_is_refused():
    api = Fake()
    assert share.handle(approve(text((PATH, "s1", content("1", "2")))), GRANTS, api) == "rejected"


@pytest.mark.parametrize("base", ["old", None])
def test_stale_copy_cannot_overwrite(base):
    api = Fake()
    assert share.handle(event(text((PATH, base, content("1", "2")))), GRANTS, api) == "rejected"
    assert api.written == []


def test_one_bad_file_stops_all():
    api = Fake()
    body = text((PATH, "s1", content("1", "2")), ("games/hunger/run.exe", None, {}))
    assert share.handle(event(body), GRANTS, api) == "rejected"
    assert api.written == []


def test_one_file_without_grant_makes_all_wait():
    api = Fake()
    body = text((PATH, "s1", content("1", "2")), ("games/other/detect.json", None, content("1", game="other")))
    assert share.handle(event(body), GRANTS, api) == "waiting"
    assert api.written == []


@pytest.mark.parametrize("path", [".share/grants.toml", ".github/workflows/share.yml", "../x"])
def test_repository_settings_are_never_read_or_written(path):
    api = Fake()
    api.read = lambda p, h: pytest.fail("읽으면 안 됨")
    assert share.handle(event(text((path, None, {}))), GRANTS, api) == "rejected"


@pytest.mark.parametrize("body", [
    "", "안녕하세요", "```json\n[]\n```", "```json\n{\"share\":1,\"files\":[]}\n```",
    "```json\n" + "[" * 60_000 + "\n```", "```json\n{\"share\":1,\"files\":[{\"path\":1}]}\n```",
    "```json\n{\"share\":1,\"files\":[{\"path\":\"games/hunger/detect.json\",\"base_sha\":\"s1\","
    "\"content\":\"\\ud800\"}]}\n```",
    text((PATH, "s1", content("1", "2")), (PATH, "s1", content("1", "2"))), text((PATH, "s1", content())),
])
def test_bad_bodies_are_refused_without_echo(body):
    api = Fake()
    assert share.handle(event(body), GRANTS, api) == "rejected"
    assert api.written == [] and len(api.comments[0]) < 120


def test_ordinary_issues_are_left_alone():
    api = Fake()
    assert share.handle(event("질문", title="질문 있어요"), GRANTS, api) == "ignored"
    assert api.comments == [] and api.closed is None


def test_edit_then_revert_blocks_approval():
    api, body = Fake(), text((PATH, "s1", content("1", "2")))
    share.handle(event(body, user=99), GRANTS, api)
    api.was_edited = True
    assert share.handle(approve(body), GRANTS, api) == "rejected"
    assert api.written == []


def test_two_files_are_one_commit_and_retried_when_the_branch_moves():
    game = {"schema": 1, "game_id": "new", "title": "New", "engine": "x", "exe_names": ["a.exe"]}
    files = (("games/new/game.json", None, game), ("games/new/detect.json", None, content("1", game="new")))
    api = Fake()
    share.handle(event(text(*files), user=99), GRANTS, api)
    api.moves = 2
    assert share.handle(approve(text(*files)), GRANTS, api) == "applied"
    assert api.written == [["games/new/game.json", "games/new/detect.json"]]


def test_running_again_after_success_is_not_a_conflict():
    api, e = Fake(), event(text((PATH, "s1", content("1", "2"))))
    assert share.handle(e, GRANTS, api) == "applied"
    assert share.handle(e, GRANTS, api) == "applied"
    assert len(api.written) == 1


def test_reviewer_is_told_what_disappears():
    api = Fake()
    share.handle(event(text((PATH, "s1", content("2"))), user=99), GRANTS, api)
    assert "빌드 기록이 빠짐" in api.comments[0]


def test_duplicate_keys_in_the_body_are_refused():
    row = json.dumps(content("1", "2"))
    body = (
        '```json\n{"share":1,"files":[{"path":"' + PATH + '","base_sha":"s1","content":'
        + row + ',"content":' + row + "}]}\n```"
    )
    assert share.handle(event(body), GRANTS, Fake()) == "rejected"
