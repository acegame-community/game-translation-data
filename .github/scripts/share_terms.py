"""행사 용어 검사. 네트워크를 다루지 않는 순수 검사다.

- 용어는 남의 번역 안내 문구에 들어가므로, 주소·꺾쇠·보이지 않는 글자를 받지 않는다(앱 event_shared.rs와 같은 규칙).
- 합치기는 더하기와 바꾸기뿐이다. 빼기는 관리자가 "용어 내리기"로 한다.
"""

from __future__ import annotations

import json
from typing import Any

from share_policy import ShareRejected
from share_text import inner, load

FIELDS = {
    "general": "일반", "medicine": "의학", "sports": "체육", "it": "IT",
    "science": "과학", "business": "경영", "public": "공공", "culture": "문화",
}
# 말한 언어와 번역 언어. 말한 언어는 비어 있어도 된다(어느 언어로 말해도 적용)
LANGS = {"ko", "en", "zh", "fr", "ja", "es", "de"}
KEYS = ("src_lang", "src", "tgt_lang", "direct", "free")
MAX_SEND = 200
MAX_ROWS = 5000
MAX_SRC, MAX_TEXT = 80, 160
# 담당자 댓글에 보일 글자 수(GitHub 댓글 상한은 65,536자)
SHOWN = 50_000
_HIDDEN = (
    (0xAD, 0xAD), (0x34F, 0x34F), (0x61C, 0x61C), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F),
    (0x2800, 0x2800), (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0), (0x200B, 0x200F), (0x2028, 0x202E), (0x2060, 0x206F),
    (0xD800, 0xF8FF), (0xFEFF, 0xFEFF), (0xFFF0, 0xFFFB), (0xE0000, 0x10FFFF),
)

Term = dict[str, str]
Terms = dict[tuple[str, str, str], Term]


def terms_path(field: str) -> str:
    return f"terms/{field}.json"


def key(row: Term) -> tuple[str, str, str]:
    """같은 용어인지 견주는 값. 띄어쓰기와 대소문자만 다르면 같은 용어다."""
    return row["src_lang"], "".join(row["src"].lower().split()), row["tgt_lang"]


def parse_terms(body: str) -> tuple[str, Terms]:
    data = load(inner(body))
    if not isinstance(data, dict) or set(data) != {"share", "kind", "field", "terms"}:
        raise ShareRejected("자료 형식이 올바르지 않습니다. 앱을 새 판으로 올려 주세요")
    if data["share"] != 2 or data["kind"] != "terms":
        raise ShareRejected("자료 형식이 올바르지 않습니다. 앱을 새 판으로 올려 주세요")
    if not isinstance(data["field"], str) or data["field"] not in FIELDS:
        raise ShareRejected("분야가 올바르지 않습니다")
    rows = data["terms"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_SEND:
        raise ShareRejected(f"용어는 한 번에 {MAX_SEND}개까지 올릴 수 있습니다")
    out: Terms = {}
    for row in rows:
        _check(row)
        if key(row) in out:
            raise ShareRejected("같은 용어가 두 번 있습니다")
        out[key(row)] = row
    return data["field"], out


def _check(row: Any) -> None:
    if not isinstance(row, dict) or set(row) != set(KEYS) or not all(isinstance(v, str) for v in row.values()):
        raise ShareRejected("용어 형식이 올바르지 않습니다")
    if row["tgt_lang"] not in LANGS or row["src_lang"] not in LANGS | {""}:
        raise ShareRejected("지원하지 않는 언어가 있습니다")
    if not any(c.isalnum() for c in row["src"]) or not (row["direct"].strip() or row["free"].strip()):
        raise ShareRejected("원문이나 번역이 빈 용어가 있습니다")
    if len(row["src"]) > MAX_SRC or max(len(row["direct"]), len(row["free"])) > MAX_TEXT:
        raise ShareRejected("너무 긴 용어가 있습니다")
    for text in (row["src"], row["direct"], row["free"]):
        low = text.lower()
        if "://" in low or "www." in low or any(c in "<>{}@`" or _hidden(c) for c in text):
            raise ShareRejected("주소, 메일, 꺾쇠, 보이지 않는 글자가 든 용어는 올릴 수 없습니다")


def _hidden(c: str) -> bool:
    n = ord(c)
    return n < 0x20 or 0x7F <= n < 0xA0 or any(a <= n <= b for a, b in _HIDDEN)


def parse_file(raw: bytes | None, field: str) -> Terms:
    if raw is None:
        return {}
    data = json.loads(raw)
    if data["schema"] != 1 or data["field"] != field:
        raise ValueError("저장소의 용어 파일이 올바르지 않습니다")
    return {key(r): r for r in data["terms"]}


def dump_file(field: str, terms: Terms) -> bytes:
    """한 줄에 용어 하나. 바뀐 줄만 차이로 보이게 차례대로 적는다."""
    if len(terms) > MAX_ROWS:
        raise ShareRejected("이 분야에 더 넣을 자리가 없습니다")
    rows = ",\n".join(line(terms[k]) for k in sorted(terms))
    return f'{{"schema": 1, "field": "{field}", "terms": [\n{rows}\n]}}\n'.encode()


def line(row: Term) -> str:
    return json.dumps({k: row[k] for k in KEYS}, ensure_ascii=False)


def merge(old: Terms, new: Terms) -> tuple[Terms, list[Term], list[tuple[Term, Term]]]:
    """합친 용어, 새로 더한 용어, 바뀐 용어(앞, 뒤)."""
    changed = [(old[k], row) for k, row in new.items() if k in old and old[k] != row]
    return {**old, **new}, [row for k, row in new.items() if k not in old], changed


def show(added: list[Term], changed: list[tuple[Term, Term]]) -> str:
    """담당자가 볼 내용. 신청자가 적은 글이 아니라 검사한 값을 다시 적는다. 용어에는 줄바꿈과 `가 없어 코드 묶음 밖으로
    나가지 못한다."""
    rows = [f"바뀜 지금: {line(a)}\n     새것: {line(b)}" for a, b in changed] + [f"새 용어: {line(r)}" for r in added]
    out, size = [], 0
    for row in rows:
        size += len(row) + 1
        if size > SHOWN:
            out.append(f"… 그 밖에 {len(rows) - len(out)}개는 길어서 줄였습니다. 위 접수 글에서 확인하세요")
            break
        out.append(row)
    return "올린 용어\n\n```text\n" + "\n".join(out) + "\n```"
