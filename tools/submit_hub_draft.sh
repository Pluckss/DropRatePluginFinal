#!/usr/bin/env bash
# Submit only after the candidate passes the release checks.
set -euo pipefail

upstream=runelite/plugin-hub
fork=Pluckss/Drop-Rate
manifest=plugins/drop-rate-properties
fork_url="https://github.com/$fork.git"
base=$(git -C hub rev-parse HEAD)
branch="drop-rate-data-$CANDIDATE"
number=
existing_draft=
open_as_draft=true
if [[ -n "${DATA_PR_NUMBER:-}" ]]; then
  open_as_draft=false
fi

test "$(gh api "repos/$fork" --jq .parent.full_name)" = "$upstream"
# Respect any existing submission from this fork, including hand-created branches.
gh api --paginate --method GET "repos/$upstream/pulls" -f state=open -f base=master -F per_page=100 \
  --jq '.[] | select(.head.repo.full_name=="Pluckss/Drop-Rate") | [.number,.head.ref,.draft] | @tsv' > open-prs.tsv
while IFS=$'\t' read -r pr head draft; do
  paths=$(gh api --paginate "repos/$upstream/pulls/$pr/files" --jq '.[].filename')
  if ! grep -Fxq "$manifest" <<< "$paths"; then continue; fi
  if [[ -n "$number" || "$paths" != "$manifest" || ! "$head" =~ ^drop-rate-data-[0-9a-f]{40}$ ]]; then
    echo "Existing submission #$pr requires maintainer attention."
    exit 1
  fi
  branch=$head
  number=$pr
  existing_draft=$draft
done < open-prs.tsv
if [[ -z "$number" ]]; then
  prior=$(gh api --method GET "repos/$upstream/pulls" -f state=closed -f base=master \
    -f "head=Pluckss:$branch" --jq '.[0].number // empty')
  if [[ -n "$prior" ]]; then
    echo "Submission #$prior for this branch was closed. Review its disposition before resubmitting."
    exit 1
  fi
fi

# Fail closed if either the reviewed pin or the approved master changed during validation.
test "$(git -C plugin ls-remote origin refs/heads/master | cut -f1)" = "$CANDIDATE"
test "$(gh api "repos/$upstream/contents/$manifest?ref=master" --jq .sha)" = "$(git -C hub rev-parse "HEAD:$manifest")"
for path in README.md LICENSE; do
  test "$(gh api "repos/$upstream/contents/$path?ref=master" --jq .sha)" = "$(git -C hub rev-parse "HEAD:$path")"
done

git -C hub add -- "$manifest"
tree=$(git -C hub write-tree)
old=$(git -C hub ls-remote "$fork_url" "refs/heads/$branch" | cut -f1)
parents=(-p "$base")
old_pin=
if [[ -n "$old" ]]; then
  git -C hub fetch --no-tags "$fork_url" "refs/heads/$branch"
  test "$(git -C hub rev-parse FETCH_HEAD)" = "$old"
  test "$(git -C hub diff --name-only "$base...$old")" = "$manifest"
  old_pin=$(git -C hub show "$old:$manifest" | sed -n 's/^commit=//p')
  [[ "$old_pin" =~ ^[0-9a-f]{40}$ ]]
  if [[ "$old_pin" != "$CANDIDATE" ]]; then
    # Never repurpose an orphaned branch belonging to a different candidate.
    test -n "$number"
    git -C plugin merge-base --is-ancestor "$old_pin" "$CANDIDATE"
  fi
  parents+=(-p "$old")
fi

if [[ -n "$number" ]]; then
  test "$(gh api "repos/$upstream/pulls/$number" --jq '[.state,.draft,.head.sha]|@tsv')" = "$(printf 'open\t%s\t%s' "$existing_draft" "$old")"
  if [[ "$existing_draft" == false ]]; then
    if [[ "$old_pin" == "$CANDIDATE" ]]; then
      echo "Pull request #$number is already in review for this candidate."
      exit 0
    fi
    echo "Pull request #$number is already in RuneLite's review queue."
    if [[ -n "${DATA_PR_NUMBER:-}" && -n "${GITHUB_OUTPUT:-}" ]]; then
      echo 'waiting=true' >> "$GITHUB_OUTPUT"
      exit 0
    fi
    exit 1
  fi
fi
submission_head=$old
if [[ "$old_pin" != "$CANDIDATE" ]]; then
  author=$(gh api user --jq '.login')
  noreply=$(gh api user --jq '(.id|tostring) + "+" + .login + "@users.noreply.github.com"')
  git -C hub config user.name "$author"
  git -C hub config user.email "$noreply"
  commit=$(git -C hub commit-tree "$tree" "${parents[@]}" -m "Update Drop Rate data to $CANDIDATE")
  gh auth setup-git --hostname github.com
  # The expected old SHA also protects a newly created branch against a concurrent writer.
  git -C hub push --force-with-lease="refs/heads/$branch:$old" "$fork_url" "$commit:refs/heads/$branch"
  submission_head=$commit
fi

{
  if [[ -n "${DATA_PR_NUMBER:-}" ]]; then
    printf '\nThis update passed the project checklist after the merged data PR.\n'
  else
    printf '\nThe submitting maintainer confirmed the project checklist for this exact candidate.\n'
  fi
  printf 'The build, loot-stack, NPC version and rarity checks passed. [Workflow run](%s/%s/actions/runs/%s)\n' \
    "$GITHUB_SERVER_URL" "$GITHUB_REPOSITORY" "$GITHUB_RUN_ID"
  printf '\nSubmitted for RuneLite review.\n'
} >> audit.md
if [[ -n "$number" ]]; then
  test "$(gh api "repos/$upstream/pulls/$number" --jq '[.state,.draft,.head.sha]|@tsv')" = "$(printf 'open\ttrue\t%s' "$submission_head")"
  old_body=$(gh api "repos/$upstream/pulls/$number" --jq .body)
  if [[ "$old_pin" != "$CANDIDATE" || "$old_body" != *"...$CANDIDATE"* ]]; then
    gh api --method PATCH "repos/$upstream/pulls/$number" -F body=@audit.md --jq .html_url
  fi
  if [[ "$open_as_draft" == false ]]; then
    gh pr ready "$number" --repo "$upstream"
    test "$(gh api "repos/$upstream/pulls/$number" --jq .draft)" = false
  fi
else
  result=$(gh api --method POST "repos/$upstream/pulls" -f base=master -f head="Pluckss:$branch" \
    -F "draft=$open_as_draft" -f title="Refresh Drop Rate wiki data" -F body=@audit.md \
    --jq '[.html_url,.draft]|@tsv')
  IFS=$'\t' read -r url actual_draft <<< "$result"
  test "$actual_draft" = "$open_as_draft"
  echo "$url"
fi
