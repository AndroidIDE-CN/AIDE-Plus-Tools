#!/usr/bin/env bash
# 按全部公开的 Release 重新生成 index.json 并提交到 main。
# 推送被拒（main 有别的提交）就取最新的 main 再算一遍：git 只接受快进，两边同时更新也不会互相覆盖。
set -euo pipefail

# 放在函数里，整个读完才执行：下面的 checkout 可能换掉这个脚本自己
main() {
  git config user.name "github-actions[bot]"
  git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
  local attempt
  for attempt in 1 2 3 4 5; do
    git fetch --quiet origin main
    git checkout --quiet --force -B main origin/main
    python3 -m packager index --out index.json
    git add index.json
    if git diff --cached --quiet; then
      return 0
    fi
    git commit --quiet -m "chore: 更新 index.json"
    if git push --quiet origin HEAD:main; then
      return 0
    fi
    sleep $((attempt * 5))
  done
  echo "推送 index.json 失败" >&2
  return 1
}

main
exit
