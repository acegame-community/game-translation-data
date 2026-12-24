"""이슈로 들어온 자료를 검사해 반영하거나 검토 대기로 둔다. GitHub Actions에서만 실행한다.

- 이슈 글은 자료로만 읽는다. 셸 명령에 넣거나 실행하지 않는다.
- 삭제 기능은 없다. 파일을 고칠 때는 신청자가 본 판(base_sha)과 지금 판이 같아야 한다.
- 검토 대기로 둘 때 글의 해시를 댓글에 남긴다. 승인할 때 해시가 같고 글을 고친 적이 없어야 한다
  (바꿨다가 되돌려 담당자가 본 것과 다른 내용이 반영되는 일 방지).
- 파일 여러 개는 한 커밋으로 함께 반영한다. 일부만 반영되는 일이 없다.
- 번역 문구([번역])는 글 하나에 다 담기지 않아 댓글로 나눠 받는다. 접수 글에 댓글마다의 SHA-256이 있어,
  댓글을 고치거나 다른 사람이 끼워 넣으면 맞지 않는다. 신청자가 끝 표시를 남기면 검사를 시작한다.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from share_policy import (
    PATH,
    ShareNeedsReview,
    ShareRejected,
    check_write,
    no_duplicates,
    parse_grants,
)
from share_terms import (
    FIELDS,
    dump_file as dump_terms,
    merge as merge_terms,
    parse_file as parse_terms_file,
    parse_terms,
    show_changed,
    terms_path,
)
from share_text import (
    add_perf,
    collect,
    dump_file,
    links,
    merge,
    parse_file,
    parse_manifest,
    parse_perf,
    perf_path,
    text_path,
)

TITLE = "[자료]"
TEXT_TITLE = "[번역]"
PERF_TITLE = "[성능]"
TERMS_TITLE = "[용어]"
DONE = "<!-- share-done -->"
APPROVE = "승인"
WAITING = "검토 대기"
BOT = "github-actions[bot]"
MAX_FILES = 3
_BODY = re.compile(r"\s*```json\n(.*)\n```\s*", re.DOTALL)
_MARK = re.compile(r"<!-- share-sha256:([0-9a-f]{64}) -->")
_BASE = re.compile(r"<!-- share-base:([0-9a-f]{1,64}) -->")


class Moved(Exception):
    """읽은 뒤 저장소가 바뀌었다. 새로 읽어 다시 검사한다."""


class Api:
    """GitHub REST. 이 저장소 밖은 부르지 않는다."""

    def __init__(self, repo: str, token: str) -> None:
        self.repo = repo
        self.base = f"https://api.github.com/repos/{repo}"
        self.token = token

    def call(self, method: str, path: str, body: Any = None, *, url: str | None = None) -> Any:
        # 읽기는 여러 번 해도 같으므로 잠깐의 오류는 다시 시도한다
        tries = 4 if method == "GET" else 1
        for n in range(1, tries + 1):
            req = urllib.request.Request(
                url or self.base + path,
                method=method,
                data=None if body is None else json.dumps(body).encode(),
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.loads(r.read() or b"null")
            except urllib.error.HTTPError as e:
                if e.code < 500 or n == tries:
                    raise
            except OSError:
                if n == tries:
                    raise
            time.sleep(2 * n)

    def head(self) -> str:
        return self.call("GET", "/git/ref/heads/main")["object"]["sha"]

    def read(self, path: str, head: str) -> tuple[bytes, str] | None:
        try:
            got = self.call("GET", f"/contents/{path}?ref={head}")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise
        if got["encoding"] != "base64":  # 1MB가 넘으면 내용을 따로 받아야 한다
            got = self.call("GET", f"/git/blobs/{got['sha']}")
        return base64.b64decode(got["content"]), got["sha"]

    def commit(self, head: str, files: list[tuple[str, bytes]], message: str) -> None:
        tree = [
            {"path": p, "mode": "100644", "type": "blob", "content": d.decode()} for p, d in files
        ]
        base = self.call("GET", f"/git/commits/{head}")["tree"]["sha"]
        made = self.call("POST", "/git/trees", {"base_tree": base, "tree": tree})
        new = self.call(
            "POST", "/git/commits", {"message": message, "tree": made["sha"], "parents": [head]}
        )
        try:
            self.call("PATCH", "/git/refs/heads/main", {"sha": new["sha"], "force": False})
        except urllib.error.HTTPError as e:
            if e.code in (409, 422):
                raise Moved from e
            raise

    def edited(self, number: int) -> bool:
        owner, name = self.repo.split("/")
        query = (
            "query($o:String!,$n:String!,$i:Int!){repository(owner:$o,name:$n)"
            "{issue(number:$i){lastEditedAt}}}"
        )
        got = self.call(
            "POST",
            "",
            {"query": query, "variables": {"o": owner, "n": name, "i": number}},
            url="https://api.github.com/graphql",
        )
        return got["data"]["repository"]["issue"]["lastEditedAt"] is not None

    def can_approve(self, login: str) -> bool:
        got = self.call("GET", f"/collaborators/{login}/permission")
        return got.get("permission") in ("admin", "write")

    def marks(self, number: int) -> list[str]:
        """우리 봇이 남긴 해시만. 신청자가 쓴 댓글은 믿지 않는다."""
        return [m for c in self._bot(number) for m in _MARK.findall(c["body"])]

    def seen_base(self, number: int) -> str | None:
        """담당자가 마지막으로 본 접수 결과가 어느 판의 번역 파일을 기준으로 했는지."""
        found = [m for c in self._bot(number) for m in _BASE.findall(c["body"])]
        return found[-1] if found else None

    def parts(self, number: int, user_id: int, approving: bool) -> list[str]:
        """신청자 본인의 댓글 가운데 한 번도 고치지 않은 것. 승인할 때는 담당자가 보기 전부터 있던 것만 센다.

        이렇게 하지 않으면 담당자가 볼 때만 좋은 글로 바꿔 두었다가 승인 직후 되돌릴 수 있다.
        """
        rows = [
            c for c in self._comments(number) if c["user"]["id"] == user_id and c["created_at"] == c["updated_at"]
        ]
        if approving:
            seen = min(c["created_at"] for c in self._bot(number) if _MARK.search(c["body"]))
            rows = [c for c in rows if c["created_at"] < seen]
        return [c["body"] for c in rows]

    def _bot(self, number: int) -> list[dict]:
        return [c for c in self._comments(number) if c["user"]["login"] == BOT and c["user"]["type"] == "Bot"]

    def _comments(self, number: int) -> list[dict]:
        found = []
        for page in range(1, 21):
            rows = self.call("GET", f"/issues/{number}/comments?per_page=100&page={page}")
            found += rows
            if len(rows) < 100:
                break
        return found

    def comment(self, number: int, text: str) -> None:
        self.call("POST", f"/issues/{number}/comments", {"body": text})

    def label(self, number: int, name: str) -> None:
        self.call("POST", f"/issues/{number}/labels", {"labels": [name]})

    def close(self, number: int, done: bool) -> None:
        reason = "completed" if done else "not_planned"
        self.call("PATCH", f"/issues/{number}", {"state": "closed", "state_reason": reason})


def digest(body: str) -> str:
    return hashlib.sha256(body.encode()).hexdigest()


def parse(body: str) -> list[tuple[str, str | None, bytes]]:
    """이슈 글 → (경로, 신청자가 본 판, 저장할 내용) 목록."""
    match = _BODY.fullmatch(body.replace("\r\n", "\n"))
    if not match:
        raise ShareRejected("자료 형식이 올바르지 않습니다. 앱에서 다시 올려 주세요")
    try:
        data = json.loads(match[1], object_pairs_hook=no_duplicates)
    except (ValueError, RecursionError) as e:
        raise ShareRejected("JSON 형식이 올바르지 않습니다") from e
    if not isinstance(data, dict) or set(data) != {"share", "files"} or data["share"] != 1:
        raise ShareRejected("자료 형식이 올바르지 않습니다. 앱을 새 판으로 올려 주세요")
    rows = data["files"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_FILES:
        raise ShareRejected("파일 수가 올바르지 않습니다")
    out = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"path", "base_sha", "content"}:
            raise ShareRejected("파일 항목이 올바르지 않습니다")
        path, base = row["path"], row["base_sha"]
        if not isinstance(path, str) or not (base is None or isinstance(base, str)):
            raise ShareRejected("파일 항목이 올바르지 않습니다")
        try:
            text = json.dumps(row["content"], ensure_ascii=False, indent=2) + "\n"
            out.append((path, base, text.encode()))
        except (UnicodeEncodeError, RecursionError) as e:
            raise ShareRejected("내용에 올바르지 않은 글자가 있습니다") from e
    if len({p for p, _, _ in out}) != len(out):
        raise ShareRejected("같은 파일이 두 번 있습니다")
    return out


def handle(event: dict[str, Any], grants: list, api: Any) -> str:
    """처리 결과: ignored, applied, waiting, rejected."""
    issue = event["issue"]
    kind = next((t for t in (TITLE, TEXT_TITLE, PERF_TITLE, TERMS_TITLE) if issue["title"].startswith(t)), None)
    if kind is None or issue["state"] != "open":
        return "ignored"
    approving = event["action"] == "labeled"
    if approving:
        if event["label"]["name"] != APPROVE or not api.can_approve(event["sender"]["login"]):
            return "ignored"
    elif kind == TEXT_TITLE:
        said = event.get("comment")
        if event["action"] != "created" or not said or not said["body"].startswith(DONE):
            return "ignored"
        if said["user"]["id"] != issue["user"]["id"]:
            return "ignored"
        # 이미 검토를 기다리는 글이면 다시 접수하지 않는다. 담당자가 본 건수가 모르는 사이 바뀌지 않게
        if api.marks(issue["number"]):
            return "ignored"
    elif event["action"] != "opened":
        return "ignored"
    number, body = issue["number"], issue["body"] or ""
    try:
        if approving and (digest(body) not in api.marks(number) or api.edited(number)):
            raise ShareRejected("접수한 뒤 글이 수정되어 반영하지 않았습니다. 새로 올려 주세요")
        user_id = issue["user"]["id"]
        if kind == TEXT_TITLE:
            game, lang, parts = parse_manifest(body)
            lines = collect(parts, api.parts(number, user_id, approving))
            job = lambda: _try_text(game, lang, lines, user_id, grants, api, number, approving)  # noqa: E731
        elif kind == PERF_TITLE:
            perf = parse_perf(body)
            job = lambda: _try_perf(perf, user_id, api, number)  # noqa: E731
        elif kind == TERMS_TITLE:
            field, terms = parse_terms(body)
            job = lambda: _try_terms(field, terms, user_id, grants, api, number, approving)  # noqa: E731
        else:
            files = parse(body)
            for path, _, _ in files:
                check_path(path)
            job = lambda: _try(files, user_id, grants, api, number, approving)  # noqa: E731
        for _ in range(5):
            try:
                reasons = job()
                break
            except Moved:
                continue
        else:
            raise ShareRejected("저장소가 계속 바뀌어 반영하지 못했습니다. 잠시 뒤 다시 올려 주세요")
        if reasons:
            lines = "\n".join(f"- {r}" for r in reasons)
            api.comment(
                number,
                f"접수했습니다. 담당자 확인을 기다립니다.\n\n{lines}\n\n이 글을 고치면 반영할 수 "
                f"없으니, 바꾸려면 새로 올려 주세요.\n\n<!-- share-sha256:{digest(body)} -->",
            )
            api.label(number, WAITING)
            return "waiting"
    except ShareRejected as e:
        api.comment(number, f"반영하지 않았습니다: {e}.")
        api.close(number, done=False)
        return "rejected"
    api.comment(number, "반영했습니다. 고맙습니다.")
    api.close(number, done=True)
    return "applied"


def _try(files, user_id: int, grants: list, api: Any, number: int, approving: bool) -> list[str]:
    """한 시점의 저장소를 기준으로 전부 검사하고 함께 반영한다. 확인할 까닭이 있으면 돌려준다."""
    head = api.head()
    current = [api.read(path, head) for path, _, _ in files]
    if all(now and now[0] == new for now, (_, _, new) in zip(current, files, strict=True)):
        return []  # 이미 같은 내용(다시 실행한 경우 포함)
    reasons: list[str] = []
    for now, (path, base, new) in zip(current, files, strict=True):
        if base != (now[1] if now else None):
            raise ShareRejected("그사이 자료가 바뀌었습니다. 새로 받은 뒤 다시 올려 주세요")
        try:
            check_write(grants, user_id, path, now[0] if now else None, new)
        except ShareNeedsReview as e:
            reasons.append(f"`{path}`: {e}")
    if reasons and not approving:
        return reasons
    name = files[0][0].split("/")[1]
    api.commit(head, [(p, d) for p, _, d in files], f"games/{name} 반영 (#{number})")
    return []


def _try_text(game, lang, lines, user_id: int, grants: list, api: Any, number: int, approving: bool) -> list[str]:
    head, path = api.head(), text_path(game, lang)
    # 다시 시도할 때마다 새로 읽는다. 처리하는 사이에 내린 게임을 되살리지 않는다
    if game in json.loads(api.read(".share/blocked.json", head)[0]):
        raise ShareRejected("이 게임의 번역 문구는 받지 않습니다")
    if api.read(f"games/{game}/game.json", head) is None:
        raise ShareRejected("먼저 이 게임의 판별 결과를 올려 주세요")
    now = api.read(path, head)
    merged, n = merge(parse_file(now[0] if now else None, game, lang), lines)
    if not n["added"] and not n["changed"]:
        return []  # 이미 같은 내용(다시 실행한 경우 포함)
    action = "update" if now else "add"
    granted = _granted(grants, user_id, action, path)
    found = links(lines)
    seen = now[1] if now else "0"
    # 담당자가 본 뒤 다른 사람의 번역이 들어왔고 그것을 바꾸게 되면, 바뀐 건수로 다시 확인받는다
    again = approving and n["changed"] and api.seen_base(number) != seen
    if again or (not approving and (not granted or found)):
        human = sum(1 for _, origin in lines.values() if origin == "h")
        reasons = [
            f"새 줄 {n['added']}, 바뀌는 줄 {n['changed']}, 이미 같은 줄 {n['same']}, 있던 번역을 지킨 줄 {n['kept']}",
            f"사람이 고친 줄 {human}, AI 번역 줄 {len(lines) - human}",
        ]
        if again:
            reasons.insert(0, "검토하는 사이 이 게임의 번역이 바뀌었습니다. 아래 건수를 확인하고 `승인` 라벨을 떼었다가 다시 붙여 주세요")
        reasons[-1] += f" <!-- share-base:{seen} -->"
        if found:
            reasons.append(f"인터넷 주소가 든 줄 {found} — 내용을 확인하세요")
        return reasons
    api.commit(head, [(path, dump_file(game, lang, merged))], f"games/{game} 번역 {n['added']}줄 더함, {n['changed']}줄 바꿈 (#{number})")
    return []


def _granted(grants: list, user_id: int, action: str, path: str) -> bool:
    return any(g.user_id == user_id and action in g.allow and any(path.startswith(p) for p in g.paths) for g in grants)


def _try_terms(field, terms, user_id: int, grants: list, api: Any, number: int, approving: bool) -> list[str]:
    head, path = api.head(), terms_path(field)
    now = api.read(path, head)
    merged, added, changed = merge_terms(parse_terms_file(now[0] if now else None, field), terms)
    if not added and not changed:
        return []  # 이미 같은 내용(다시 실행한 경우 포함)
    new = dump_terms(field, merged)
    seen = now[1] if now else "0"
    # 담당자가 본 뒤 다른 사람의 용어가 들어왔고 그것을 바꾸게 되면, 바뀐 내용으로 다시 확인받는다
    again = approving and changed and api.seen_base(number) != seen
    if again or (not approving and not _granted(grants, user_id, "update" if now else "add", path)):
        reasons = [f"{FIELDS[field]} 분야: 새 용어 {added}, 바뀌는 용어 {len(changed)} <!-- share-base:{seen} -->"]
        if again:
            reasons.insert(0, "검토하는 사이 이 분야의 용어가 바뀌었습니다. 아래 내용을 확인하고 `승인` 라벨을 떼었다가 다시 붙여 주세요")
        if changed:
            reasons.append(show_changed(changed))
        return reasons
    api.commit(head, [(path, new)], f"{FIELDS[field]} 용어 {added}개 더함, {len(changed)}개 바꿈 (#{number})")
    return []


def _try_perf(perf: dict[str, Any], user_id: int, api: Any, number: int) -> list[str]:
    head, path = api.head(), perf_path(user_id)
    now = api.read(path, head)
    new = add_perf(now[0] if now else None, perf)
    if not now or now[0] != new:
        api.commit(head, [(path, new)], f"성능 기록 반영 (#{number})")
    return []


def check_path(path: str) -> None:
    if not PATH.fullmatch(path):
        raise ShareRejected("올릴 수 없는 경로입니다")


def main() -> None:
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text("utf-8"))
    root = Path(__file__).parents[2]
    grants = parse_grants(tomllib.loads((root / ".share/grants.toml").read_text("utf-8")))
    api = Api(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    try:
        print("결과:", handle(event, grants, api))
    except Exception:
        # 신청자가 답 없이 기다리지 않게 알리고, 실행은 실패로 남겨 담당자가 다시 돌리게 한다
        api.comment(
            event["issue"]["number"],
            "처리하는 중 문제가 생겨 끝내지 못했습니다. 담당자가 다시 처리합니다.",
        )
        raise


if __name__ == "__main__":
    sys.exit(main())
