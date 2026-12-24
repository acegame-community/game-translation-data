"""이슈로 들어온 자료를 검사해 반영하거나 검토 대기로 둔다. GitHub Actions에서만 실행한다.

- 이슈 글은 자료로만 읽는다. 셸 명령에 넣거나 실행하지 않는다.
- 삭제 기능은 없다. 파일을 고칠 때는 신청자가 본 판(base_sha)과 지금 판이 같아야 한다.
- 검토 대기로 둘 때 글의 해시를 댓글에 남긴다. 승인할 때 해시가 같고 글을 고친 적이 없어야 한다
  (바꿨다가 되돌려 담당자가 본 것과 다른 내용이 반영되는 일 방지).
- 파일 여러 개는 한 커밋으로 함께 반영한다. 일부만 반영되는 일이 없다.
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

TITLE = "[자료]"
APPROVE = "승인"
WAITING = "검토 대기"
BOT = "github-actions[bot]"
MAX_FILES = 3
_BODY = re.compile(r"\s*```json\n(.*)\n```\s*", re.DOTALL)
_MARK = re.compile(r"<!-- share-sha256:([0-9a-f]{64}) -->")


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
        found = []
        for page in range(1, 11):
            rows = self.call("GET", f"/issues/{number}/comments?per_page=100&page={page}")
            for c in rows:
                if c["user"]["login"] == BOT and c["user"]["type"] == "Bot":
                    found += _MARK.findall(c["body"])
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
    if not issue["title"].startswith(TITLE) or issue["state"] != "open":
        return "ignored"
    approving = event["action"] == "labeled"
    if approving:
        if event["label"]["name"] != APPROVE or not api.can_approve(event["sender"]["login"]):
            return "ignored"
    elif event["action"] != "opened":
        return "ignored"
    number, body = issue["number"], issue["body"] or ""
    try:
        if approving and (digest(body) not in api.marks(number) or api.edited(number)):
            raise ShareRejected("접수한 뒤 글이 수정되어 반영하지 않았습니다. 새로 올려 주세요")
        files = parse(body)
        for path, _, _ in files:
            check_path(path)
        for _ in range(5):
            try:
                reasons = _try(files, issue["user"]["id"], grants, api, number, approving)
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
