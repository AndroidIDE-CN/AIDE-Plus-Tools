#!/usr/bin/env bash
# 发布一个包：先建草稿、传完附件，再公开。应用与索引只看公开的 Release，不会看到缺附件的。
set -euo pipefail

directory=$1 tag=$2 channel=$3
repository=$GITHUB_REPOSITORY

# 同名的公开 Release 不覆盖：下载过它的人记着原来的校验值
if gh release view "$tag" --repo "$repository" --json isDraft --jq .isDraft 2>/dev/null | grep -qx false; then
  echo "$tag 已经发布过" >&2
  exit 1
fi

# 上次没传完的草稿
gh api --paginate "repos/$repository/releases" --jq '.[] | select(.draft) | [.id, .tag_name] | @tsv' |
  while IFS=$'\t' read -r id name; do
    if [ "$name" = "$tag" ]; then
      gh api --method DELETE "repos/$repository/releases/$id"
    fi
  done

flags=()
if [ "$channel" = preview ]; then
  flags+=(--prerelease --latest=false)
fi
gh release create "$tag" --repo "$repository" --draft --target "$GITHUB_SHA" --title "$tag" \
  --notes-file "$directory/$tag.md" "${flags[@]}" \
  "$directory/$tag-android-arm64.zip" "$directory/$tag.json" "$directory/$tag.sha256"
gh release edit "$tag" --repo "$repository" --draft=false
