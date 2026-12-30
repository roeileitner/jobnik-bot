#!/bin/sh
# Keep state.json (what was already sent) as the only file on the branch "state", without history. Used by scan.yml.
set -e
[ -f state.json ] || exit 0
if git show FETCH_HEAD:state.json 2>/dev/null | cmp -s - state.json; then exit 0; fi
blob=$(git hash-object -w state.json)
tree=$(printf '100644 blob %s\tstate.json\n' "$blob" | git mktree)
name=${GITHUB_REPOSITORY_OWNER:-bot}  # GitHub fills these in: the repository's owner, with their no-reply address
commit=$(git -c user.name="$name" -c user.email="${GITHUB_REPOSITORY_OWNER_ID:-0}+$name@users.noreply.github.com" commit-tree "$tree" -m state)
for wait in 5 10 15 20 25 0; do
  git push -f origin "$commit:refs/heads/state" && exit 0
  sleep "${SAVE_WAIT:-$wait}"
done
echo "The state could not be saved"
exit 1
