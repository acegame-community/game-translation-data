"""공유 공간 올리기 검사: 지정한 사람·디렉터리·수정만(2026-12-24 주인님 결정)."""

import json

import pytest

from share_policy import (
    ShareNeedsReview,
    ShareNoGrant,
    ShareRejected,
    check_write,
    parse_grants,
)

PATH = "games/hunger/detect.json"
GRANTS = parse_grants(
    {"grant": [
        {"user_id": 7, "paths": ["games/hunger/"], "allow": ["update"]},
        {"user_id": 8, "paths": ["games/"], "allow": ["update", "add"]},
    ]}
)


def detect(*builds, game="hunger", **row):
    base = {"verdict": "partial", "compression": ["Oodle"], "anticheat": ["EasyAntiCheat"]}
    return json.dumps(
        {"schema": 1, "game_id": game, "results": [{"build": b, **base, **row} for b in builds]}
    ).encode()


def test_named_user_can_update_only_the_named_directory():
    check_write(GRANTS, 7, PATH, detect("1"), detect("1", "2"))
    with pytest.raises(ShareNoGrant):
        other = detect("1", game="other")
        check_write(GRANTS, 7, "games/other/detect.json", other, other)
    with pytest.raises(ShareNoGrant):
        other = detect("1", game="hunger-2")
        check_write(GRANTS, 7, "games/hunger-2/detect.json", other, other)


def test_update_grant_cannot_add_a_file():
    with pytest.raises(ShareNoGrant):
        check_write(GRANTS, 7, PATH, None, detect("1"))
    check_write(GRANTS, 8, PATH, None, detect("1"))


def test_ungranted_user_waits_for_review_but_bad_content_is_refused():
    with pytest.raises(ShareNoGrant):
        check_write(GRANTS, 99, PATH, detect("1"), detect("1"))
    with pytest.raises(ShareRejected):
        check_write(GRANTS, 99, PATH, detect("1"), b"{}")


@pytest.mark.parametrize("new", [b"", b"{}", b"[]", b"null", detect()])
def test_emptying_a_file_is_refused(new):
    with pytest.raises(ShareRejected):
        check_write(GRANTS, 7, PATH, detect("1"), new)


def test_removing_an_entry_waits_for_review():
    with pytest.raises(ShareNeedsReview):
        check_write(GRANTS, 7, PATH, detect("1", "2"), detect("2", "3"))


@pytest.mark.parametrize("path", [
    "games/hunger/../other/detect.json", "/games/hunger/detect.json",
    "games/hunger/detect.json\n",
    "games\\hunger\\detect.json", "games/hunger/run.exe", ".share/grants.toml", ".github/workflows/x.yml",
    "Games/hunger/detect.json", "games/hunger/%2e%2e/detect.json",
])
def test_other_paths_are_refused_even_for_wide_grants(path):
    with pytest.raises(ShareRejected, match="경로"):
        check_write(GRANTS, 8, path, detect("1"), detect("1"))


@pytest.mark.parametrize("new", [
    detect("1", "1"), detect("1", game="other"), detect("1", extra="x"),
    detect("1", verdict="yes"),
    detect("1", verdict=["partial"]), detect("1", compression=[r"C:\Users\me\game"]),
    detect("1", compression=["/home/me/game"]), detect("a\u202eb"), b"\xff", b"[" * 200_000,
    b'{"schema":1,"schema":1}', b" " * 300_000,
])
def test_bad_content_is_refused(new):
    with pytest.raises(ShareRejected):
        check_write(GRANTS, 7, PATH, detect("1"), new)


@pytest.mark.parametrize("row", [
    {"user_id": "7", "paths": ["games/"], "allow": ["update"]},
    {"user_id": True, "paths": ["games/"], "allow": ["update"]},
    {"user_id": 7, "paths": [""], "allow": ["update"]},
    {"user_id": 7, "paths": ["games/hunger"], "allow": ["update"]},
    {"user_id": 7, "paths": ["games/"], "allow": ["delete"]},
])
def test_bad_grant_table_is_refused(row):
    with pytest.raises(ValueError):
        parse_grants({"grant": [row]})


def test_seed_files_of_the_new_repository_are_valid():
    import tomllib
    from pathlib import Path

    from share_policy import validate

    root = Path(__file__).parents[2]
    files = sorted(root.glob("games/*/*.json"))
    assert files
    for f in files:
        validate(f.parent.name, f.stem, f.read_bytes())
    assert parse_grants(tomllib.loads((root / ".share/grants.toml").read_text("utf-8"))) == []


def test_emptying_values_inside_an_entry_waits_for_review():
    with pytest.raises(ShareNeedsReview, match="anticheat"):
        check_write(GRANTS, 7, PATH, detect("1"), detect("1", anticheat=[]))
    path = "games/hunger/patch-status.json"

    def status(note):
        row = {"build": "1", "status": "works", "note": note}
        return json.dumps({"schema": 1, "game_id": "hunger", "results": [row]}).encode()

    with pytest.raises(ShareNeedsReview, match="note"):
        check_write(GRANTS, 7, path, status("확인"), status(""))
    check_write(GRANTS, 7, path, status("확인"), status("참고 https://example.com/a"))


def test_long_game_ids_are_refused():
    name = "a" * 81
    with pytest.raises(ShareRejected, match="경로"):
        check_write(GRANTS, 8, f"games/{name}/detect.json", None, detect("1", game=name))
