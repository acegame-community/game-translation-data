#!/usr/bin/env bash
# 최신 main에서 스크립트를 돌려 바뀐 파일을 올린다. 그사이 다른 반영이 있었으면 처음부터 다시 계산한다.
# 저장소의 작업 폴더를 되돌리므로 GitHub Actions에서만 돌린다. 쓰임: push.sh <커밋 글> <스크립트> <폴더...>
set -euo pipefail
[ "${GITHUB_ACTIONS:-}" = true ] || { echo "GitHub Actions에서만 돌립니다"; exit 1; }
message=$1 script=$2
shift 2
branch=$(git rev-parse --abbrev-ref HEAD)
for _ in 1 2 3 4 5; do
  git fetch -q --depth=1 origin "$branch"
  git reset -q --hard FETCH_HEAD
  python3 "$script"
  git add -A -- "$@"
  git diff --cached --quiet && { echo "바뀐 것 없음"; exit 0; }
  git -c user.name="github-actions[bot]" -c user.email="41898282+github-actions[bot]@users.noreply.github.com" commit -qm "$message"
  git push -q origin "HEAD:$branch" && exit 0
done
exit 1
