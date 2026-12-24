"""공유 공간(GitHub 저장소) 올리기 검사: 지정한 사람, 지정한 디렉터리, 수정만.

삭제·이름 바꾸기는 함수 자체를 두지 않는다. 내용을 비우거나 줄이는 수정은 삭제와 같으므로
함께 막거나 보류한다. 네트워크·DB를 다루지 않는 순수 검사다.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

MAX_BYTES = 256 * 1024
PATH = re.compile(r"games/(?=[a-z0-9-]{1,80}/)([a-z0-9]+(?:-[a-z0-9]+)*)/(game|detect|patch-status)\.json")
_GRANT_PATH = re.compile(r"games/(?:[a-z0-9]+(?:-[a-z0-9]+)*/)?|terms/")
# 사용자 이름이 드러나는 폴더 경로
_PRIVATE_PATH = re.compile(r"(?<![a-z])[a-z]:[\\/]|\\\\[^\\]|/(?:home|users)/", re.IGNORECASE)
_VERDICTS = {"possible", "partial", "impossible", "unknown"}
_STATUSES = {"works", "partial", "broken"}


class ShareRejected(ValueError):
    """올릴 수 없는 요청."""


class ShareNeedsReview(ValueError):
    """바로 반영하지 않고 담당자가 확인할 요청."""


class ShareNoGrant(ShareNeedsReview):
    """내용은 올바르지만 바로 반영할 권한이 없는 사람의 제안."""


@dataclass(frozen=True)
class Grant:
    user_id: int
    paths: tuple[str, ...]
    allow: frozenset[str]


def parse_grants(data: dict[str, Any]) -> list[Grant]:
    """권한표(TOML을 읽은 값)를 확인한다. 하나라도 틀리면 전체를 거절한다."""
    grants = []
    for row in data.get("grant", []):
        user_id, paths, allow = row.get("user_id"), row.get("paths"), row.get("allow")
        if type(user_id) is not int or user_id <= 0:
            raise ValueError("권한표: user_id는 GitHub 계정 번호여야 합니다")
        if not isinstance(paths, list) or not paths or not all(
            isinstance(p, str) and _GRANT_PATH.fullmatch(p) for p in paths
        ):
            raise ValueError("권한표: paths는 games/, games/<게임>/, terms/ 이어야 합니다")
        if not isinstance(allow, list) or not allow or not set(allow) <= {"update", "add"}:
            raise ValueError("권한표: allow는 update, add만 됩니다")
        grants.append(Grant(user_id, tuple(paths), frozenset(allow)))
    return grants


def check_write(
    grants: list[Grant], user_id: int, path: str, old: bytes | None, new: bytes
) -> None:
    """통과하면 돌려주는 값이 없다. 내용이 틀리면 거절, 내용은 맞고 권한이 없으면 검토 대기.

    `user_id`는 GitHub이 알려 준 작성자 계정 번호, `old`는 지금 저장소에 있는 파일이다.
    """
    match = PATH.fullmatch(path)
    if not match:
        raise ShareRejected("올릴 수 없는 경로입니다")
    fresh = validate(match[1], match[2], new)
    action = "add" if old is None else "update"
    reasons = [] if old is None else _removed(match[2], old, fresh)
    if any(
        g.user_id == user_id and action in g.allow and any(path.startswith(p) for p in g.paths)
        for g in grants
    ):
        if reasons:
            raise ShareNeedsReview("; ".join(reasons))
        return
    raise ShareNoGrant("; ".join(["담당자가 확인한 뒤 반영합니다", *reasons]))


def validate(game_id: str, kind: str, raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_BYTES:
        raise ShareRejected("파일이 너무 큽니다")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=no_duplicates)
    except (ValueError, RecursionError) as exc:
        raise ShareRejected("JSON 형식이 올바르지 않습니다") from exc
    if not isinstance(data, dict):
        raise ShareRejected("JSON 객체여야 합니다")
    if type(data.get("schema")) is not int or data["schema"] != 1 or data.get("game_id") != game_id:
        raise ShareRejected("schema나 game_id가 올바르지 않습니다")
    if kind == "game":
        _keys(data, {"schema", "game_id", "title", "engine", "exe_names"})
        _text(data["title"], 200)
        _text(data["engine"], 100)
        _texts(data["exe_names"], need=True)
        return data
    _keys(data, {"schema", "game_id", "results"})
    results = data["results"]
    if not isinstance(results, list) or not results or len(results) > 1000:
        raise ShareRejected("results가 비었거나 너무 많습니다")
    builds = set()
    for row in results:
        if not isinstance(row, dict):
            raise ShareRejected("results 항목이 올바르지 않습니다")
        if kind == "detect":
            _keys(row, {"build", "verdict", "compression", "anticheat"})
            _choice(row["verdict"], _VERDICTS)
            _texts(row["compression"])
            _texts(row["anticheat"])
        else:
            _keys(row, {"build", "status", "note"})
            _choice(row["status"], _STATUSES)
            _text(row["note"], 500, empty=True)
        _text(row["build"], 100)
        if row["build"] in builds:
            raise ShareRejected("같은 빌드가 두 번 있습니다")
        builds.add(row["build"])
    return data


def _removed(kind: str, old: bytes, fresh: dict[str, Any]) -> list[str]:
    """빠지거나 비워진 것. 사용자가 쓴 글은 그대로 옮기지 않고 종류만 적는다."""
    try:
        before = json.loads(old.decode("utf-8"))
        if kind == "game":
            lost = set(before["exe_names"]) - set(fresh["exe_names"])
            return ["있던 실행 파일 이름이 빠짐"] if lost else []
        rows = {r["build"]: r for r in fresh["results"]}
        found = set()
        for was in before["results"]:
            now = rows.get(was["build"])
            if now is None:
                found.add("있던 빌드 기록이 빠짐")
                continue
            for key, value in was.items():
                if isinstance(value, list) and set(value) - set(now[key]):
                    found.add(f"있던 {key} 값이 빠짐")
                elif isinstance(value, str) and value and not now[key]:
                    found.add(f"있던 {key} 내용을 비움")
        return sorted(found)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return ["지금 파일을 비교할 수 없음"]


def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _keys(data: dict[str, Any], expected: set[str]) -> None:
    if set(data) != expected:
        raise ShareRejected("항목이 빠졌거나 정하지 않은 항목이 있습니다")


def _choice(value: Any, allowed: set[str]) -> None:
    if not isinstance(value, str) or value not in allowed:
        raise ShareRejected("정한 값이 아닙니다")


def _text(value: Any, limit: int, *, empty: bool = False) -> None:
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()):
        raise ShareRejected("글 항목이 비었거나 너무 깁니다")
    if any(not c.isprintable() for c in value):
        raise ShareRejected("글 항목에 제어 문자가 있습니다")
    if _PRIVATE_PATH.search(value):
        raise ShareRejected("PC 폴더 경로는 올릴 수 없습니다")


def _texts(value: Any, *, need: bool = False) -> None:
    if not isinstance(value, list) or len(value) > 50 or (need and not value):
        raise ShareRejected("목록 항목이 비었거나 너무 많습니다")
    for item in value:
        _text(item, 200)
