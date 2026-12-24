"""한 게임의 번역 문구를 내리고, 다시 올라오지 않게 막는다. 저장소 관리자가 Actions에서 실행한다.

파일만 고친다. 예전 커밋에는 남으므로, 기록에서도 지워야 하면 README의 안내를 따른다.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from share_text import GAME_ID


def takedown(root: Path, game: str) -> int:
    """내린 파일 수. 게임 이름이 틀리면 아무것도 바꾸지 않는다."""
    if not GAME_ID.fullmatch(game):
        raise ValueError("게임 이름은 games/ 아래 폴더 이름이어야 합니다")
    if not (root / "games" / game).is_dir():
        raise ValueError(f"games/{game} 폴더가 없습니다. 이름을 확인하세요")
    path = root / ".share/blocked.json"
    blocked = set(json.loads(path.read_text("utf-8")))
    path.write_text(json.dumps(sorted(blocked | {game}), indent=2) + "\n", "utf-8", newline="\n")
    files = list((root / "games" / game).glob("text-*.json"))
    for file in files:
        file.unlink()
    return len(files)


if __name__ == "__main__":
    game = os.environ["GAME"]
    count = takedown(Path(__file__).parents[2], game)
    print("내린 파일:", count)
    what = f"번역 파일 {count}개를 내리고" if count else "내릴 번역 파일이 없어"
    if out := os.environ.get("GITHUB_STEP_SUMMARY"):
        link = f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/issues?q=is%3Aissue+in%3Abody+{game}"
        Path(out).write_text(
            f"`{game}`: {what} 차단 목록에 올렸습니다.\n\n**남은 일**: 접수 글의 댓글에는 번역이 "
            f"그대로 있습니다. [접수 글 찾기]({link})에서 `[번역]` 글을 열어 하나씩 삭제하세요.\n",
            "utf-8",
        )
    sys.exit(0)
