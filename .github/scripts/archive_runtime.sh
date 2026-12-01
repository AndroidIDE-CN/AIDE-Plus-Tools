#!/usr/bin/env bash
# 把用到的 Termux deb 另存成 Release：Termux 的软件源只留最新版，存一份才能重打旧包，也是发布 LGPL 库时的对应来源。
set -euo pipefail

directory=$1
repository=$GITHUB_REPOSITORY

for folder in "$directory"/*/; do
  tag=$(basename "$folder")
  if gh release view "$tag" --repo "$repository" >/dev/null 2>&1; then
    continue
  fi
  gh release create "$tag" --repo "$repository" --target "$GITHUB_SHA" --title "$tag" --latest=false \
    --notes-file "$directory/$tag.md" "$folder"*
done
