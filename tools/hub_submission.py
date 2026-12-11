"""Prepare one manifest update against an actual RuneLite Plugin Hub checkout."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess


MANIFEST = Path("plugins/drop-rate-properties")
PLUGIN_URL = "https://github.com/Pluckss/DropRatePluginFinal.git"
PLUGIN_REPO = "Pluckss/DropRatePluginFinal"
# First release candidate audited before enabling automatic drafts (Hub PR #22237).
AUDITED_COMMIT = "4304448604bef984b1af250b39e3ed5e2036aa6c"
AUDITED_HUB_RULES = "221325853ef921143dff99f51b82f1f071e72124"
MAINTENANCE_PREFIXES = ("tools/", ".github/workflows/")
DATA = {
    f"src/main/resources/{name}.json"
    for name in (
        "droprates_clean", "rare_drop_table", "npc_versions", "rdt_quantities",
        "clue_droprates", "minigame_droprates", "special_droprates",
    )
}


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def is_ancestor(plugin, older, newer):
    return subprocess.run(["git", "-C", str(plugin), "merge-base", "--is-ancestor", older, newer],
                          stderr=subprocess.DEVNULL).returncode == 0


def changed_files(plugin, older, newer):
    return git(plugin, "diff", "--name-only", "--no-renames", older, newer).splitlines()


def check_merged_data_pr(plugin, number, candidate):
    endpoint = f"repos/{PLUGIN_REPO}/pulls/{number}"
    pr = json.loads(subprocess.check_output(["gh", "api", endpoint]))
    approved = pr["merge_commit_sha"]
    require(pr["merged"] and is_ancestor(plugin, approved, candidate)
            and pr["base"]["ref"] == "master"
            and pr["head"]["repo"]["full_name"] == PLUGIN_REPO
            and pr["head"]["ref"] == "automation/wiki-drop-data",
            "The candidate must be the merged commit of the crawler's data PR.")
    require(0 < pr["changed_files"] <= len(DATA), "Unexpected number of files in the data PR.")
    files = json.loads(subprocess.check_output(["gh", "api", f"{endpoint}/files"]))
    require(len(files) == pr["changed_files"]
            and all(file["status"] == "modified" and file["filename"] in DATA for file in files),
            "The crawler PR must change only the existing generated drop data.")
    merged_files = set(changed_files(plugin, approved + "^1", approved))
    require(merged_files and merged_files <= DATA, "The merge must contain a real data-only change.")
    intervening = [file for file in changed_files(plugin, approved, candidate)
                   if file != "CLAUDE.md" and not file.startswith(MAINTENANCE_PREFIXES)]
    require(not intervening, "Master includes additional changes that need the manual Hub review: "
            + ", ".join(intervening))


def check_automatic_release(plugin, published, candidate, rules):
    require(rules == AUDITED_HUB_RULES, "Plugin Hub instructions changed. Run the manual preview and review.")
    baseline = AUDITED_COMMIT if is_ancestor(plugin, published, AUDITED_COMMIT) else published
    require(is_ancestor(plugin, baseline, candidate), "The candidate must include the last audited release.")
    extra = [file for file in changed_files(plugin, baseline, candidate)
             if file not in DATA and file != "CLAUDE.md" and not file.startswith(MAINTENANCE_PREFIXES)]
    require(not extra, "These changes require the manual Hub review: " + ", ".join(extra))


def license_text(path):
    return re.sub(r"(?m)^Copyright .*", "Copyright", path.read_text(encoding="utf-8")).strip()


def check_plugin(plugin, hub):
    require(license_text(plugin / "LICENSE") == license_text(hub / "LICENSE"),
            "The complete BSD licence differs from upstream.")
    props = dict(line.split("=", 1) for line in
                 (plugin / "runelite-plugin.properties").read_text(encoding="utf-8").splitlines()
                 if "=" in line and not line.startswith(("#", "!")))
    require(all(props.get(k, "").strip() for k in ("displayName", "author", "description", "tags", "plugins")),
            "Missing plugin manifest fields.")
    require(props.get("build") in {"standard", "gradle"}, "Unexpected build type.")
    require("pluginMainClass" in (plugin / "build.gradle").read_text(encoding="utf-8"),
            "Missing pluginMainClass.")
    png = (plugin / "icon.png").read_bytes()
    require(png.startswith(b"\x89PNG\r\n\x1a\n") and png[12:16] == b"IHDR", "Invalid PNG icon.")
    width, height = struct.unpack(">II", png[16:24])
    require(0 < width <= 48 and 0 < height <= 72, "Icon exceeds Plugin Hub limits.")
    examples = subprocess.run(["git", "-C", str(plugin), "grep", "-q", "-E",
                               "ExamplePlugin|ExampleConfig|com\\.example", "--", "src"])
    require(examples.returncode == 1, "Template leftovers or an unreadable source tree.")
    require((plugin / "README.md").stat().st_size > 0, "Empty project README.")
    for file in sorted(DATA | {"src/main/resources/drop_metadata.json"}):
        data = json.loads((plugin / file).read_text(encoding="utf-8"))
        require(isinstance(data, dict) and data, f"Empty or invalid data in {file}.")
    return width, height


def audit(args):
    plugin, hub, candidate = args.plugin, args.hub, args.candidate
    require(re.fullmatch(r"[a-f0-9]{40}", candidate), "Expected a full lowercase commit SHA.")
    require(git(plugin, "rev-parse", "HEAD") == candidate, "Checkout does not match the candidate.")
    if args.approved_data_pr:
        check_merged_data_pr(plugin, args.approved_data_pr, candidate)
    for repo in [plugin, hub]:
        require(subprocess.run(["git", "-C", str(repo), "diff", "--quiet", "HEAD"]).returncode == 0,
                f"Tracked files differ from HEAD in {repo}.")
    manifest = hub / MANIFEST
    original = manifest.read_bytes()
    lines = original.decode("utf-8").splitlines()
    require(len(lines) == 2 and f"repository={PLUGIN_URL}" in lines, "Unexpected Hub manifest.")
    current = next((s[7:] for s in lines if s.startswith("commit=")), "")
    require(re.fullmatch(r"[a-f0-9]{40}", current), "Invalid upstream pin.")
    print(f"Published {current}\nCandidate {candidate}", flush=True)
    if candidate == current:
        print("Already published.")
        return False
    if subprocess.run(["git", "-C", str(plugin), "cat-file", "-e", current + "^{commit}"],
                      stderr=subprocess.DEVNULL).returncode:
        git(plugin, "fetch", "--no-tags", PLUGIN_URL, current)
    require(is_ancestor(plugin, current, candidate),
            "Stop: merge the published Hub pin into plugin master first to preserve its history.")

    changes = changed_files(plugin, current, candidate)
    resources = sorted(set(changes) & DATA)
    if not resources:
        print("No generated drop data changed.")
        return False
    rules = git(hub, "rev-parse", "HEAD:README.md")
    if args.approved_data_pr:
        check_automatic_release(plugin, current, candidate, rules)
    else:
        extra = [file for file in changes if file not in DATA and not file.startswith(MAINTENANCE_PREFIXES)]
        require(not extra or args.reviewed_other_changes,
                "Review changes outside generated data and maintenance tools: " + ", ".join(extra))
    width, height = check_plugin(plugin, hub)
    licence = git(hub, "rev-parse", "HEAD:LICENSE")
    rules_url = f"https://github.com/runelite/plugin-hub/blob/{git(hub, 'rev-parse', 'HEAD')}/README.md"
    review_id = hashlib.sha256(f"{candidate}:{current}:{rules}:{licence}".encode()).hexdigest()
    report = [
        "Refresh the bundled Drop Rate data from the OSRS Wiki.", "",
        f"Plugin comparison: https://github.com/Pluckss/DropRatePluginFinal/compare/{current}...{candidate}",
        f"Plugin Hub instructions: {rules_url}", "", "Files in the complete comparison:", "",
        *(f"- `{path}`" for path in changes), "",
        f"Checked the complete BSD licence, plugin properties, main class, {width}×{height} icon,",
        "template names, README presence and all eight JSON resources.",
    ]
    if args.approved_data_pr:
        report.extend([
            f"Approved data update: https://github.com/{PLUGIN_REPO}/pull/{args.approved_data_pr}",
            "The README, runtime source and dependency declarations match the reviewed release baseline.",
            "The current Plugin Hub instructions match the audited instructions.",
        ])
    else:
        report.extend([
            "The submitting maintainer must review README accuracy, dependency verification,",
            "Jagex compliance, the data changes and the current Plugin Hub instructions.",
            "", f"Review confirmation: `{review_id}`",
        ])
    report.append("")
    args.report.write_text("\n".join(report), encoding="utf-8")
    print("\n".join(report))
    if args.confirmation:
        require(args.confirmation == review_id, "The review confirmation does not match this candidate and rules.")
    if args.prepare:
        manifest.write_bytes(original.replace(f"commit={current}".encode(), f"commit={candidate}".encode()))
        require(git(hub, "diff", "--name-only") == MANIFEST.as_posix(), "Unexpected Hub diff.")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plugin", type=Path, required=True)
    parser.add_argument("--hub", type=Path, required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--prepare", action="store_true", help="Write just the local Hub manifest.")
    parser.add_argument("--confirmation")
    parser.add_argument("--approved-data-pr", type=int, help="Verify a merged data-only crawler pull request.")
    parser.add_argument("--reviewed-other-changes", action="store_true")
    result = audit(parser.parse_args())
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print(f"changed={str(result).lower()}", file=output)
