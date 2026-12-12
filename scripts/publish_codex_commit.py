"""Publish one completed Codex task commit to the matching GitHub branch."""

import argparse
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_URL = "https://github.com/jbora890/v2v-dashcam-link"
GITHUB_REMOTE_URLS = {
    REPOSITORY_URL,
    "git@github.com:jbora890/v2v-dashcam-link",
    "ssh://git@github.com/jbora890/v2v-dashcam-link",
    "ssh://git@ssh.github.com:443/jbora890/v2v-dashcam-link",
}


def git(*args):
    result = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    return result.stdout.rstrip("\n")


def is_project_remote(output):
    urls = output.splitlines()
    return (
        len(urls) == 1
        and urls[0].rstrip("/").lower().removesuffix(".git") in GITHUB_REMOTE_URLS
    )


def remote_branches():
    refs = {}
    for line in git("ls-remote", "--heads", "origin").splitlines():
        commit, ref = line.split("\t")
        refs[ref] = commit
    return refs


def publish(branch, base):
    if not branch or git("branch", "--show-current") != branch:
        raise ValueError("The checkout is no longer on the task's starting branch.")
    if not is_project_remote(git("remote", "get-url", "--all", "origin")) or not (
        is_project_remote(git("remote", "get-url", "--push", "--all", "origin"))
    ):
        raise ValueError("The origin fetch and push URLs must both point to the V2V GitHub repository.")

    head = git("rev-parse", "HEAD")
    parents = git("show", "-s", "--format=%P", head).split()
    if parents != [base]:
        raise ValueError("Expected one task commit directly after the recorded starting commit.")

    ref = f"refs/heads/{branch}"
    refs = remote_branches()
    remote_head = refs.get(ref)
    if remote_head == head:
        return head
    if remote_head is None and base not in refs.values():
        raise ValueError("The new branch does not start at a published branch tip.")
    if remote_head is not None and remote_head != base:
        raise ValueError("The GitHub branch has a different starting commit. The task commit is still local.")

    try:
        git(
            "push", "--no-follow-tags", "--recurse-submodules=no", "origin",
            f"{head}:{ref}",
        )
    except subprocess.CalledProcessError:
        if remote_branches().get(ref) != head:
            raise
        return head

    if remote_branches().get(ref) != head:
        raise ValueError("Git accepted the push, but the branch tip could not be verified.")
    return head


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--branch", required=True, help="branch recorded before the task")
    parser.add_argument("--base", required=True, help="full commit SHA recorded before the task")
    args = parser.parse_args()
    try:
        head = publish(args.branch, args.base)
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        print(f"Codex publication stopped. {error}", file=sys.stderr)
        return 1

    print(f"GitHub branch {args.branch} contains {head}.")
    print(f"{REPOSITORY_URL}/commit/{head}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
