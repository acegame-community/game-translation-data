"""저장소의 자료를 세어 통계 표를 만든다. 내용이 바뀌었을 때만 쓴다."""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path
from typing import Any

OUT = ("stats/stats.json", "stats/README.md")


def build(root: Path) -> dict[str, bytes]:
    groups: dict[tuple, list[int]] = {}
    for path in sorted((root / "stats/reports").glob("*.json")):
        data = json.loads(path.read_text("utf-8"))
        for pc in data["pcs"]:
            for row in pc["rows"]:
                groups.setdefault((row["use"], row["model"], pc["gpu"], pc["vram_gb"]), []).append(row["ms"])
    perf = [
        {"use": u, "model": m, "gpu": g, "vram_gb": v, "ms": round(statistics.median(ms)), "reports": len(ms)}
        for (u, m, g, v), ms in sorted(groups.items())
    ]
    games = []
    for path in sorted((root / "games").glob("*/game.json")):
        game: dict[str, Any] = json.loads(path.read_text("utf-8"))
        detect = path.with_name("detect.json")
        builds = len(json.loads(detect.read_text("utf-8"))["results"]) if detect.exists() else 0
        text = path.with_name("text-ko.json")
        lines = json.loads(text.read_text("utf-8"))["lines"] if text.exists() else {}
        human = sum(1 for _, origin in lines.values() if origin == "h")
        games.append(
            {"game_id": game["game_id"], "title": game["title"], "builds": builds, "lines_ko": len(lines), "human_ko": human}
        )
    data = {"schema": 1, "performance": perf, "games": games}
    use = {"screen": "화면", "voice": "음성"}
    md = ["# 통계", "", "자료가 반영될 때 자동으로 만듭니다. 손으로 고치지 마세요.", "", "## 게임", ""]
    md += ["| 게임 | 판별한 빌드 | 한국어 번역 줄 | 그중 사람이 고친 줄 |", "|---|---:|---:|---:|"]
    md += [f"| {_cell(g['title'])} | {g['builds']} | {g['lines_ko']:,} | {g['human_ko']:,} |" for g in games]
    md += ["", "## PC 성능", "", "그 PC에서 한 번 번역하는 데 걸린 가운데 시간입니다.", ""]
    if perf:
        md += ["| 용도 | 모델 | 그래픽 카드 | 그래픽 메모리 | 걸린 시간 | 기록 수 |", "|---|---|---|---:|---:|---:|"]
        md += [
            f"| {use[p['use']]} | `{p['model']}` | {p['gpu']} | {p['vram_gb']}GB | {p['ms'] / 1000:.2f}초 | {p['reports']} |"
            for p in perf
        ]
    else:
        md += ["아직 올라온 기록이 없습니다."]
    files = (json.dumps(data, ensure_ascii=False, indent=1) + "\n", "\n".join(md) + "\n")
    return {name: text.encode() for name, text in zip(OUT, files, strict=True)}


def changed(root: Path) -> dict[str, bytes]:
    return {
        name: data
        for name, data in build(root).items()
        if not (root / name).exists() or (root / name).read_bytes() != data
    }


def _cell(text: str) -> str:
    """제목은 사용자가 쓴 글이라 표나 링크로 읽히지 않게 한다."""
    return "".join("\\" + c if c in "\\|[]<>*_`#!&" else c for c in text)


def main() -> None:
    root = Path(__file__).parents[2]
    for name, data in changed(root).items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
        print("바뀜:", name)


if __name__ == "__main__":
    sys.exit(main())
