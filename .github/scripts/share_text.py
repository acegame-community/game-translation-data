"""번역 문구와 성능 기록 검사. 네트워크를 다루지 않는 순수 검사다.

- 번역은 원문 없이 받는다. 줄마다 지문(이름공간·열쇠·원문을 합친 SHA-256의 앞 32자)과 번역만 있다.
- 지운 줄을 만들 수 없다. 합치기는 더하기와 바꾸기뿐이다.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from share_policy import ShareRejected, no_duplicates

GAME_ID = re.compile(r"(?=.{1,80}\Z)[a-z0-9]+(?:-[a-z0-9]+)*")
LANGS = {"ko"}
MAX_PARTS = 100
MAX_LINES = 60_000
MAX_TEXT = 2000
MAX_PCS = 5
MAX_FILE = 20 * 1024 * 1024
HUMAN, MACHINE = "h", "m"
_FP = re.compile(r"[0-9a-f]{32}")
_SHA = re.compile(r"[0-9a-f]{64}")
_FENCE = re.compile(r"\s*```json\n(.*)\n```\s*", re.DOTALL)
_HANGUL = re.compile(r"[가-힣]")
_LINK = re.compile(r"https?://|www\.", re.IGNORECASE)
# 줄바꿈·탭을 뺀 제어 문자, 보이는 차례를 뒤집는 문자, 짝 없는 대리 문자(앱 community_text.rs와 같은 규칙)
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")
_PRIVATE = re.compile(r"(?<![a-z])[a-z]:[\\/]users[\\/]|/(?:home|users)/", re.IGNORECASE)
_GPU = re.compile(r"(?:NVIDIA|AMD|Intel|Qualcomm)[A-Za-z0-9 ()+-]{2,60}")
_MODEL = re.compile(r"[a-z0-9][a-z0-9._:-]{1,59}")
_APP = re.compile(r"\d{1,3}\.\d{1,3}\.\d{1,3}")

Lines = dict[str, list[str]]


def text_path(game: str, lang: str) -> str:
    return f"games/{game}/text-{lang}.json"


def inner(body: str) -> str:
    match = _FENCE.fullmatch(body.replace("\r\n", "\n"))
    if not match:
        raise ShareRejected("자료 형식이 올바르지 않습니다. 앱에서 다시 올려 주세요")
    return match[1]


def load(text: str) -> Any:
    try:
        return json.loads(text, object_pairs_hook=no_duplicates)
    except (ValueError, RecursionError) as e:
        raise ShareRejected("JSON 형식이 올바르지 않습니다") from e


def parse_manifest(body: str) -> tuple[str, str, list[str]]:
    """접수 글 → (게임, 언어, 조각들의 SHA-256)."""
    data = load(inner(body))
    if not isinstance(data, dict) or set(data) != {"share", "kind", "game_id", "lang", "parts"}:
        raise ShareRejected("자료 형식이 올바르지 않습니다. 앱을 새 판으로 올려 주세요")
    game, lang, parts = data["game_id"], data["lang"], data["parts"]
    if data["share"] != 2 or data["kind"] != "text":
        raise ShareRejected("자료 형식이 올바르지 않습니다. 앱을 새 판으로 올려 주세요")
    if not isinstance(game, str) or not GAME_ID.fullmatch(game) or not isinstance(lang, str) or lang not in LANGS:
        raise ShareRejected("게임이나 언어가 올바르지 않습니다")
    if not isinstance(parts, list) or not 1 <= len(parts) <= MAX_PARTS or len(set(map(str, parts))) != len(parts):
        raise ShareRejected("조각 목록이 올바르지 않습니다")
    if not all(isinstance(p, str) and _SHA.fullmatch(p) for p in parts):
        raise ShareRejected("조각 목록이 올바르지 않습니다")
    return game, lang, parts


def collect(parts: list[str], comments: list[str]) -> Lines:
    """접수 글에 적힌 해시와 같은 댓글만 모은다. 하나라도 없거나 바뀌었으면 거절한다."""
    found = {}
    for body in comments:
        match = _FENCE.fullmatch(body.replace("\r\n", "\n"))
        if match:
            found[hashlib.sha256(match[1].encode()).hexdigest()] = match[1]
    lines: Lines = {}
    for part in parts:
        if part not in found:
            raise ShareRejected("자료 일부가 없거나 수정되었습니다. 새로 올려 주세요")
        rows = load(found[part])
        if not isinstance(rows, dict) or not rows or lines.keys() & rows.keys():
            raise ShareRejected("번역 줄 형식이 올바르지 않습니다")
        lines |= rows
    check_lines(lines)
    return lines


def check_lines(lines: Lines) -> None:
    if len(lines) > MAX_LINES:
        raise ShareRejected("번역 줄이 너무 많습니다")
    for fp, row in lines.items():
        if not _FP.fullmatch(fp) or not isinstance(row, list) or len(row) != 2:
            raise ShareRejected("번역 줄 형식이 올바르지 않습니다")
        text, origin = row
        if not isinstance(text, str) or origin not in (HUMAN, MACHINE):
            raise ShareRejected("번역 줄 형식이 올바르지 않습니다")
        if not text.strip() or len(text) > MAX_TEXT:
            raise ShareRejected("비었거나 너무 긴 번역이 있습니다")
        # 한글이 없는 줄은 원문을 그대로 옮긴 것일 수 있다
        if not _HANGUL.search(text):
            raise ShareRejected("한글이 없는 줄이 있습니다. 게임 원문은 받지 않습니다")
        if _CONTROL.search(text):
            raise ShareRejected("번역에 제어 문자가 있습니다")
        if _PRIVATE.search(text):
            raise ShareRejected("PC 폴더 경로는 올릴 수 없습니다")


def parse_file(raw: bytes | None, game: str, lang: str) -> Lines:
    if raw is None:
        return {}
    data = json.loads(raw)
    if data["schema"] != 1 or data["game_id"] != game or data["lang"] != lang:
        raise ValueError("저장소의 번역 파일이 올바르지 않습니다")
    return data["lines"]


def dump_file(game: str, lang: str, lines: Lines) -> bytes:
    """한 줄에 번역 하나. 바뀐 줄만 차이로 보이게 지문 순서로 적는다."""
    rows = ",\n".join(
        f'"{fp}": {json.dumps(lines[fp], ensure_ascii=False)}' for fp in sorted(lines)
    )
    out = f'{{"schema": 1, "game_id": "{game}", "lang": "{lang}", "lines": {{\n{rows}\n}}}}\n'.encode()
    if len(out) > MAX_FILE:
        raise ShareRejected("이 게임의 번역 파일이 너무 커집니다")
    return out


def merge(old: Lines, new: Lines) -> tuple[Lines, dict[str, int]]:
    """더하기와 바꾸기만. AI 번역은 있던 번역을 바꾸지 못한다."""
    out, count = dict(old), {"added": 0, "changed": 0, "same": 0, "kept": 0}
    for fp, row in new.items():
        was = old.get(fp)
        if was is None:
            count["added"] += 1
        elif was == row or (was[0] == row[0] and row[1] == MACHINE):
            count["same"] += 1
            continue
        elif row[1] == MACHINE:
            count["kept"] += 1
            continue
        else:
            count["changed"] += 1
        out[fp] = row
    return out, count


def links(lines: Lines) -> int:
    return sum(1 for text, _ in lines.values() if _LINK.search(text))


# ---------------------------------------------------------------- 성능 기록


def parse_perf(body: str) -> dict[str, Any]:
    data = load(inner(body))
    if not isinstance(data, dict) or set(data) != {"share", "kind", "gpu", "vram_gb", "ram_gb", "app", "rows"}:
        raise ShareRejected("성능 기록 형식이 올바르지 않습니다")
    if data["share"] != 2 or data["kind"] != "perf":
        raise ShareRejected("성능 기록 형식이 올바르지 않습니다")
    if not isinstance(data["gpu"], str) or not _GPU.fullmatch(data["gpu"]):
        raise ShareRejected("그래픽 카드 이름이 올바르지 않습니다")
    _whole(data["vram_gb"], 1, 512)
    _whole(data["ram_gb"], 1, 4096)
    if not isinstance(data["app"], str) or not _APP.fullmatch(data["app"]):
        raise ShareRejected("앱 판이 올바르지 않습니다")
    rows = data["rows"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 10:
        raise ShareRejected("성능 줄 수가 올바르지 않습니다")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"model", "use", "ms", "count"}:
            raise ShareRejected("성능 기록 형식이 올바르지 않습니다")
        if not isinstance(row["model"], str) or not _MODEL.fullmatch(row["model"]):
            raise ShareRejected("모델 이름이 올바르지 않습니다")
        if row["use"] not in ("screen", "voice") or (row["model"], row["use"]) in seen:
            raise ShareRejected("성능 기록 형식이 올바르지 않습니다")
        seen.add((row["model"], row["use"]))
        _whole(row["ms"], 1, 600_000)
        _whole(row["count"], 20, 10_000_000)
    return data


def perf_path(user_id: int) -> str:
    return f"stats/reports/{user_id}.json"


def add_perf(old: bytes | None, data: dict[str, Any]) -> bytes:
    """계정마다 파일 하나에 PC를 몇 대까지만 둔다. 같은 PC는 새 기록으로 바꾼다."""
    new = {k: data[k] for k in ("gpu", "vram_gb", "ram_gb", "app", "rows")}
    pcs = json.loads(old)["pcs"] if old else []
    pcs = [p for p in pcs if (p["gpu"], p["ram_gb"]) != (new["gpu"], new["ram_gb"])] + [new]
    return (json.dumps({"schema": 1, "pcs": pcs[-MAX_PCS:]}, ensure_ascii=False, indent=2) + "\n").encode()


def _whole(value: Any, low: int, high: int) -> None:
    if type(value) is not int or not low <= value <= high:
        raise ShareRejected("숫자가 정한 범위를 벗어났습니다")
