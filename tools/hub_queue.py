"""Find a reviewed drop-data merge that can be sent to RuneLite."""

import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess

from hub_submission import MANIFEST, PLUGIN_REPO, PLUGIN_URL, git, is_ancestor, require


UPSTREAM = "runelite/plugin-hub"
FORK = "Pluckss/Drop-Rate"
CRAWLER_BRANCH = "automation/wiki-drop-data"


def api(endpoint, **fields):
    flags = [args for name, value in fields.items() for args in ("-f", f"{name}={value}")]
    return json.loads(subprocess.check_output(["gh", "api", "--method", "GET", endpoint, *flags]))


def pull_requests(repo, state, **filters):
    flags = [args for name, value in filters.items() for args in ("-f", f"{name}={value}")]
    pages = json.loads(subprocess.check_output(
        ["gh", "api", "--paginate", "--slurp", "--method", "GET", f"repos/{repo}/pulls",
         "-f", f"state={state}", "-f", "base=master", "-F", "per_page=100", *flags]))
    return [pr for page in pages for pr in page]


def latest_data_pr(plugin, candidate):
    prs = pull_requests(PLUGIN_REPO, "closed", head=f"Pluckss:{CRAWLER_BRANCH}")
    by_commit = {pr["merge_commit_sha"]: pr for pr in prs
                 if pr["merged_at"] and pr["head"]["repo"]
                 and pr["head"]["repo"]["full_name"] == PLUGIN_REPO}
    if not by_commit:
        return None
    for commit in git(plugin, "rev-list", "--first-parent", candidate).splitlines():
        if commit in by_commit:
            return by_commit[commit]
    return None


def pin(repo, ref):
    result = api(f"repos/{repo}/contents/{MANIFEST.as_posix()}", ref=ref)
    text = base64.b64decode(result["content"]).decode("utf-8")
    match = re.fullmatch(rf"repository={re.escape(PLUGIN_URL)}\r?\ncommit=([a-f0-9]{{40}})\s*", text)
    require(match, f"Unexpected Plugin Hub manifest on {repo}.")
    return match.group(1)


def known_commit(plugin, sha):
    if subprocess.run(["git", "-C", str(plugin), "cat-file", "-e", sha + "^{commit}"],
                      stderr=subprocess.DEVNULL).returncode:
        git(plugin, "fetch", "--no-tags", PLUGIN_URL, sha)
    return sha


def ready_submission():
    for pr in pull_requests(UPSTREAM, "open"):
        if pr["draft"] or not pr["head"]["repo"] or pr["head"]["repo"]["full_name"] != FORK:
            continue
        files = api(f"repos/{UPSTREAM}/pulls/{pr['number']}/files", per_page=100)
        if any(file["filename"] == MANIFEST.as_posix() for file in files):
            return pr
    return None


def resolve(plugin, candidate, number):
    approved = api(f"repos/{PLUGIN_REPO}/pulls/{number}") if number else latest_data_pr(plugin, candidate)
    if not approved:
        print("No merged crawler data update to submit.")
        return "idle", ""
    data_commit = known_commit(plugin, approved["merge_commit_sha"])
    published = known_commit(plugin, pin(UPSTREAM, "master"))
    if is_ancestor(plugin, data_commit, published):
        print(f"Plugin Hub already publishes data PR #{approved['number']}.")
        return "covered", ""
    active = ready_submission()
    if active:
        in_review = known_commit(plugin, pin(FORK, active["head"]["sha"]))
        if is_ancestor(plugin, data_commit, in_review):
            print(f"Hub PR #{active['number']} already contains data PR #{approved['number']}.")
            return "covered", ""
        print(f"Data PR #{approved['number']} is queued behind Hub PR #{active['number']}.")
        return "waiting", ""
    return "ready", approved["number"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plugin", required=True, type=Path)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--number", type=int)
    args = parser.parse_args()
    require(re.fullmatch(r"[a-f0-9]{40}", args.candidate), "Expected an exact commit.")
    status, number = resolve(args.plugin, args.candidate, args.number)
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print(f"status={status}\nnumber={number}", file=output)
