"""공유 용어 하나를 내린다. 저장소 관리자가 Actions에서 실행한다. 예전 커밋과 접수 글에는 남는다."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from share_terms import FIELDS, dump_file, key, parse_file, terms_path


def takedown(root: Path, field: str, src: str) -> int:
    """내린 용어 수(언어가 다른 같은 원문을 모두 내린다). 찾지 못하면 아무것도 바꾸지 않는다."""
    if field not in FIELDS:
        raise ValueError("분야가 올바르지 않습니다")
    path = root / terms_path(field)
    terms = parse_file(path.read_bytes() if path.exists() else None, field)
    want = key({"src_lang": "", "src": src, "tgt_lang": ""})[1]
    kept = {k: v for k, v in terms.items() if k[1] != want}
    if len(kept) == len(terms):
        raise ValueError("그 용어가 없습니다. 원문을 확인하세요")
    path.write_bytes(dump_file(field, kept))
    return len(terms) - len(kept)


if __name__ == "__main__":
    print("내린 용어:", takedown(Path(__file__).parents[2], os.environ["FIELD"], os.environ["SRC"]))
    sys.exit(0)
