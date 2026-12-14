#!/usr/bin/env bash
# 新 tag 先用草稿；已有官方 tag 只替换同名附件，Release 与下载地址保持不变。
set -euo pipefail

directory=$1 tag=$2 channel=$3
repository=$GITHUB_REPOSITORY

flags=()
if [ "$channel" = preview ]; then
  flags+=(--prerelease --latest=false)
else
  flags+=(--latest=true)
fi

if gh release view "$tag" --repo "$repository" --json isDraft >/dev/null 2>&1; then
  # --clobber 只更换这三个同名附件，不删除 Release，也不碰旧 -N tag。
  gh release upload "$tag" --repo "$repository" --clobber \
    "$directory/$tag-android-arm64.zip" "$directory/$tag.json" "$directory/$tag.sha256"
  gh release edit "$tag" --repo "$repository" --title "$tag" \
    --notes-file "$directory/$tag.md" "${flags[@]}" --draft=false
else
  gh release create "$tag" --repo "$repository" --draft --target "$GITHUB_SHA" --title "$tag" \
    --notes-file "$directory/$tag.md" "${flags[@]}" \
    "$directory/$tag-android-arm64.zip" "$directory/$tag.json" "$directory/$tag.sha256"
  gh release edit "$tag" --repo "$repository" --draft=false
fi
