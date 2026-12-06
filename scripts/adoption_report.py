#!/usr/bin/env python3
"""Adoption report (G6): which repositories call each reusable workflow of platform-ci-workflows,
at which release, and whether the workflow file they run differs from the latest release.

Sources (one or both):
  --clones DIR     every git clone under DIR (the hub's repositories/ folder); reads the commit of
                   origin/HEAD (else origin/main, origin/master), never the checked-out branch.
                   Offline: run `git fetch` first for fresh results.
  --github OWNER   every non-archived repository of OWNER (user or organization) through the GitHub
                   REST API at its default branch. Token from GITHUB_TOKEN or GH_TOKEN.
  --public-only    drop private repositories of the GitHub source (counted, not listed). Use it
                   whenever the report is published, e.g. from this public repository's Actions.
                   It cannot be combined with --clones: a clone does not say whether its
                   repository is private.

A repository found by both sources is counted once, from the GitHub snapshot. When GitHub cannot
read a repository that a clone also holds, the clone snapshot is used and the report says so.
GitHub workflows are read at one commit: the default branch is resolved to its SHA first.
Workflow files that are not UTF-8 text are reported as skipped, not fatal.

Release tags (v<major>.<minor>.<patch>) come from this repository's git history
(--platform-repo, default: this checkout; it needs the tags, e.g. checkout fetch-depth: 0).

Output: Markdown on stdout, plus --markdown FILE and --json FILE. Exit 0 on a report, 1 when a
source or the tags cannot be read, 2 on usage errors. A stale caller is reported, not an error.

Usage: python scripts/adoption_report.py --clones ~/code/bookchaowalit-empire/repositories \
         [--github bookchaowalit ...] [--json report.json] [--markdown report.md]   (needs PyYAML)
"""

import argparse
import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
SELF = "bookchaowalit/platform-ci-workflows"
USES_RE = re.compile(r"^bookchaowalit/platform-ci-workflows/\.github/workflows/([A-Za-z0-9_.-]+\.ya?ml)@(\S+)$")
TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
REMOTE_RE = re.compile(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?/?$")


class WorkflowLoader(yaml.SafeLoader):
    """SafeLoader without YAML 1.1 booleans, so job IDs such as `on` or `yes` stay strings."""


WorkflowLoader.yaml_implicit_resolvers = {
    key: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:bool"]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}

DEFAULT_REFS = ("refs/remotes/origin/HEAD", "refs/remotes/origin/main", "refs/remotes/origin/master")


class SourceError(Exception):
    pass


def git(cwd, *args, check=True, raw=False):
    result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=not raw)
    if check and result.returncode != 0:
        stderr = result.stderr.decode("utf-8", "replace") if raw else result.stderr
        raise SourceError(f"git {' '.join(args[:2])} failed in {cwd}: {stderr.strip()}")
    return result


def decode(blob):
    """Workflow file bytes as text (a UTF-8 BOM is allowed), or None when they are not UTF-8."""
    try:
        return blob.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


class Releases:
    """Release tags of platform-ci-workflows and per-workflow file comparison with the latest."""

    def __init__(self, repo):
        self.repo = repo
        out = git(repo, "for-each-ref", "refs/tags/v*", "--format=%(refname:short) %(*objectname) %(objectname)").stdout
        tags = []
        for line in out.splitlines():
            name, *ids = line.split()
            match = TAG_RE.match(name)
            if match:
                tags.append((tuple(int(x) for x in match.groups()), name, ids[0]))
        if not tags:
            raise SourceError(f"no release tags (vX.Y.Z) in {repo}: fetch the tags first")
        tags.sort()
        self.order = [name for _, name, _ in tags]
        self.sha_of = {name: sha for _, name, sha in tags}
        self.tags_at = {}
        for name in self.order:
            self.tags_at.setdefault(self.sha_of[name], []).append(name)
        self.latest = self.order[-1]
        self.reusable = self._reusable_at(self.sha_of[self.latest])
        self._exists = {}
        self._status = {}

    def _reusable_at(self, sha):
        """Workflow files of the latest release that declare `on: workflow_call`."""
        names = git(self.repo, "ls-tree", "-z", "--name-only", sha, ".github/workflows/").stdout.split("\0")
        reusable = []
        for path in filter(None, names):
            if not path.endswith((".yml", ".yaml")):
                continue
            try:
                doc = yaml.load(git(self.repo, "show", f"{sha}:{path}").stdout, Loader=WorkflowLoader)  # noqa: S506
            except yaml.YAMLError:
                continue
            on = doc.get("on") if isinstance(doc, dict) else None
            if on == "workflow_call" or (isinstance(on, (dict, list)) and "workflow_call" in on):
                reusable.append(path.rsplit("/", 1)[1])
        return sorted(reusable)

    def exists(self, sha):
        if sha not in self._exists:
            self._exists[sha] = git(self.repo, "cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0
        return self._exists[sha]

    def resolve(self, ref):
        if SHA_RE.match(ref):
            return ref
        result = git(self.repo, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}", check=False)
        return result.stdout.strip() if result.returncode == 0 else None

    def release(self, sha):
        return self.tags_at[sha][-1] if sha in self.tags_at else None

    def behind(self, release):
        return None if release is None else len(self.order) - 1 - self.order.index(release)

    def file_status(self, workflow, sha):
        if sha is None or not self.exists(sha):
            return "unknown"
        key = (workflow, sha)
        if key not in self._status:
            same = git(self.repo, "diff", "--quiet", sha, self.sha_of[self.latest], "--",
                       f".github/workflows/{workflow}", check=False).returncode == 0
            self._status[key] = "same" if same else "differs"
        return self._status[key]


def calls_in(repo, path, text):
    """Reusable-workflow calls in one workflow file: (calls, error)."""
    if text is None:
        return [], "not UTF-8 text"
    try:
        doc = yaml.load(text, Loader=WorkflowLoader)  # noqa: S506 - SafeLoader subclass
    except yaml.YAMLError as error:
        return [], f"invalid YAML: {str(error).splitlines()[0]}"
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    if not isinstance(jobs, dict):
        return [], None
    calls = []
    for job_id, job in jobs.items():
        if not isinstance(job, dict) or not isinstance(job.get("uses"), str):
            continue
        match = USES_RE.match(job["uses"].strip())
        if not match:
            continue
        with_ = job.get("with")
        secrets = job.get("secrets")
        calls.append({
            "repo": repo,
            "file": path,
            "job": str(job_id),
            "workflow": match.group(1),
            "ref": match.group(2),
            "with": sorted(str(k) for k in with_) if isinstance(with_, dict) else [],
            "secrets": "inherit" if secrets == "inherit" else sorted(str(k) for k in secrets) if isinstance(secrets, dict) else [],
        })
    return calls, None


def scan_clones(root):
    """Yield (repo, files) for each clone, files = [(path, text)]; (repo, None, reason) when skipped."""
    seen = set()
    for dirpath, dirnames, filenames in os.walk(root):
        if ".git" not in dirnames and ".git" not in filenames:
            continue
        dirnames[:] = []
        clone = pathlib.Path(dirpath)
        remote = git(clone, "remote", "get-url", "origin", check=False)
        match = REMOTE_RE.search(remote.stdout.strip()) if remote.returncode == 0 else None
        repo = f"{match.group(1)}/{match.group(2)}" if match else str(clone)
        if not match:
            yield repo, None, "no GitHub origin remote"
            continue
        if repo.lower() in seen:
            yield repo, None, f"duplicate clone at {clone}"
            continue
        seen.add(repo.lower())
        ref = next((r for r in DEFAULT_REFS if git(clone, "rev-parse", "--verify", "-q", r, check=False).returncode == 0), None)
        if ref is None:
            yield repo, None, "no origin/HEAD, origin/main or origin/master"
            continue
        listing = git(clone, "ls-tree", "-z", "--name-only", ref, ".github/workflows/", check=False).stdout.split("\0")
        files = []
        for path in filter(None, listing):
            if path.endswith((".yml", ".yaml")):
                files.append((path, decode(git(clone, "show", f"{ref}:{path}", raw=True).stdout)))
        yield repo, files, None


class GitHub:
    def __init__(self):
        self.api = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
        self.token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""

    def request(self, url, raw=False):
        if not url.startswith("http"):
            url = self.api + url
        headers = {"Accept": "application/vnd.github.raw+json" if raw else "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "platform-ci-workflows-adoption-report"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as response:
            body = response.read()
            link = response.headers.get("Link", "")
        nxt = re.search(r'<([^>]+)>;\s*rel="next"', link)
        return body if raw else json.loads(body), nxt.group(1) if nxt else None

    def pages(self, url):
        items = []
        while url:
            page, url = self.request(url)
            items.extend(page)
        return items

    def repos(self, owner):
        login = None
        if self.token:
            try:
                login = self.request("/user")[0].get("login")
            except urllib.error.HTTPError:
                login = None  # GITHUB_TOKEN of a workflow cannot read /user
        if login and login.lower() == owner.lower():
            return self.pages("/user/repos?affiliation=owner&per_page=100")
        try:
            return self.pages(f"/orgs/{urllib.parse.quote(owner)}/repos?type=all&per_page=100")
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
        return self.pages(f"/users/{urllib.parse.quote(owner)}/repos?type=owner&per_page=100")

    def head(self, repo, branch):
        """Commit SHA of a branch, so every file of one repository is read from the same commit."""
        try:
            sha = self.request(f"/repos/{repo}/branches/{urllib.parse.quote(branch, safe='')}")[0]["commit"]["sha"]
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None  # empty repository: no commit yet
            raise
        if not isinstance(sha, str) or not SHA_RE.match(sha):
            raise ValueError("branch API returned no commit SHA")
        return sha

    def workflow_files(self, repo, branch):
        sha = self.head(repo, branch)
        if sha is None:
            return []
        query = "?ref=" + sha
        try:
            listing = self.request(f"/repos/{repo}/contents/.github/workflows{query}")[0]
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return []
            raise
        files = []
        for entry in listing if isinstance(listing, list) else []:
            if entry.get("type") == "file" and entry["name"].endswith((".yml", ".yaml")):
                path = entry["path"]
                text = self.request(f"/repos/{repo}/contents/{urllib.parse.quote(path)}{query}", raw=True)[0]
                files.append((path, decode(text)))
        return files


def scan_github(owners, stats, public_only=False):
    client = GitHub()
    for owner in owners:
        try:
            repos = client.repos(owner)
        except (urllib.error.URLError, OSError, ValueError) as error:
            reason = getattr(error, "code", None) or getattr(error, "reason", None) or type(error).__name__
            raise SourceError(f"cannot list the repositories of {owner} ({reason})") from None
        for meta in repos:
            if meta.get("archived"):
                stats["archived_skipped"] += 1
                continue
            if public_only and meta.get("private", True) is not False:
                stats["private_skipped"] += 1
                continue
            repo = meta["full_name"]
            try:
                yield repo, client.workflow_files(repo, meta["default_branch"]), None
            except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as error:
                reason = getattr(error, "code", None) or getattr(error, "reason", None) or type(error).__name__
                yield repo, None, f"cannot read workflows from GitHub ({reason})"


def build(sources, releases, stats):
    """sources: iterables of (repo, files, reason); a later source replaces an earlier snapshot."""
    snapshots, failures, notes = {}, {}, []
    for index, source in enumerate(sources):
        for repo, files, reason in source:
            key = repo.lower()
            if key == SELF:
                continue
            if files is None:
                if key not in snapshots:
                    failures[key] = {"repo": repo, "reason": reason}
                elif snapshots[key][2] < index:  # a later source failed: keep the earlier snapshot, say so
                    notes.append({"repo": repo, "reason": f"{reason}; the report uses the clone snapshot instead"})
                else:  # e.g. a second clone of a repository already read from this source
                    notes.append({"repo": repo, "reason": reason})
                continue
            snapshots[key] = (repo, files, index)
            failures.pop(key, None)
    calls, skipped = [], list(failures.values()) + notes
    for repo, files, _ in snapshots.values():
        for path, text in files:
            found, error = calls_in(repo, path, text)
            if error:
                skipped.append({"repo": repo, "file": path, "reason": error})
            calls.extend(found)
    for call in calls:
        sha = releases.resolve(call["ref"])
        call["sha"] = sha
        call["release"] = releases.release(sha) if sha else None
        call["releases_behind"] = releases.behind(call["release"])
        call["file_status"] = releases.file_status(call["workflow"], sha)
    workflows = {}
    for name in sorted({c["workflow"] for c in calls} | set(releases.reusable)):
        mine = [c for c in calls if c["workflow"] == name]
        per_repo = {}
        for call in mine:
            per_repo.setdefault(call["repo"], []).append(call)
        def repo_status(items):
            states = {c["file_status"] for c in items}
            return "differs" if "differs" in states else "unknown" if "unknown" in states else "same"
        by_release = {}
        for call in mine:
            label = call["release"] or ("untagged" if call["file_status"] != "unknown" else "unknown")
            by_release[label] = by_release.get(label, 0) + 1
        workflows[name] = {
            "repos": len(per_repo),
            "calls": len(mine),
            "by_release": dict(sorted(by_release.items(), key=lambda kv: -kv[1])),
            "in_latest_release": name in releases.reusable,
            "repos_on_latest_tag": sum(all(c["release"] == releases.latest for c in items) for items in per_repo.values()),
            "repos_file_same": sum(repo_status(items) == "same" for items in per_repo.values()),
            "repos_file_differs": sum(repo_status(items) == "differs" for items in per_repo.values()),
            "repos_unknown": sum(repo_status(items) == "unknown" for items in per_repo.values()),
            "repos_untagged": len({c["repo"] for c in mine if c["release"] is None and c["file_status"] != "unknown"}),
            "untagged_calls": sum(c["release"] is None and c["file_status"] != "unknown" for c in mine),
        }
    return {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat(),
        "latest_release": releases.latest,
        "scanned_repos": len(snapshots),
        "archived_skipped": stats["archived_skipped"],
        "private_skipped": stats["private_skipped"],
        "sources": stats["sources"],
        "workflows": workflows,
        "calls": sorted(calls, key=lambda c: (c["workflow"], c["repo"], c["file"], c["job"])),
        "skipped": skipped,
    }


def markdown(report):
    lines = [
        "# Adoption report: platform-ci-workflows",
        "",
        f"Generated {report['generated_at']} from {', '.join(report['sources'])}. Latest release "
        f"`{report['latest_release']}`. Scanned {report['scanned_repos']} repositories"
        f" ({report['archived_skipped']} archived skipped"
        + (f", {report['private_skipped']} private left out" if report["private_skipped"] else "") + ").",
        "",
        "\"File same\" means the caller's pinned commit has the same workflow file as the latest release,"
        " whatever its tag; \"differs\" callers miss a change to that file.",
        "",
        "| workflow | repos | calls | most used release | on latest tag | file same | file differs | unknown pin | untagged repos (calls) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for name, w in report["workflows"].items():
        top = "{} ({})".format(*next(iter(w["by_release"].items()))) if w["by_release"] else "-"
        lines.append(f"| `{name}` | {w['repos']} | {w['calls']} | {top} | {w['repos_on_latest_tag']} | "
                     f"{w['repos_file_same']} | {w['repos_file_differs']} | {w['repos_unknown']} | "
                     f"{w['repos_untagged']} ({w['untagged_calls']}) |")
    stale = [c for c in report["calls"] if c["file_status"] != "same"]
    lines += ["", f"## Callers whose workflow file differs from the latest or is unknown ({len(stale)})", ""]
    if stale:
        lines += ["| repo | workflow | job | release | releases behind | file |", "|---|---|---|---|---|---|"]
        for c in stale:
            release = c["release"] or (c["sha"][:7] if c["sha"] else c["ref"])
            behind = "" if c["releases_behind"] is None else c["releases_behind"]
            lines.append(f"| {c['repo']} | `{c['workflow']}` | {c['job']} | {release} | {behind} | {c['file_status']} |")
    else:
        lines.append("None.")
    lines += ["", f"## Skipped ({len(report['skipped'])})", ""]
    lines += [f"- {s['repo']}{' ' + s['file'] if s.get('file') else ''}: {s['reason']}" for s in report["skipped"]] or ["None."]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--clones", action="append", default=[], help="folder of git clones (repeatable)")
    parser.add_argument("--github", action="append", default=[], help="GitHub user or organization (repeatable)")
    parser.add_argument("--public-only", action="store_true", help="drop private repositories of the GitHub source")
    parser.add_argument("--platform-repo", default=str(ROOT), help="platform-ci-workflows checkout with tags")
    parser.add_argument("--json", help="write the full report as JSON")
    parser.add_argument("--markdown", help="write the summary as Markdown")
    args = parser.parse_args(argv)
    if not args.clones and not args.github:
        parser.error("give --clones and/or --github")
    if args.public_only and args.clones:
        parser.error("--public-only cannot be combined with --clones: clone visibility is unknown")
    stats = {"archived_skipped": 0, "private_skipped": 0, "sources": [f"clones {c}" for c in args.clones] + [f"github {o}" for o in args.github]}
    try:
        releases = Releases(pathlib.Path(args.platform_repo))
        for folder in args.clones:
            if not pathlib.Path(folder).is_dir():
                raise SourceError(f"--clones {folder} is not a folder")
        sources = [scan_clones(folder) for folder in args.clones]
        if args.github:
            sources.append(scan_github(args.github, stats, public_only=args.public_only))  # last: wins
        report = build(sources, releases, stats)
    except SourceError as error:
        print(f"adoption report: {error}", file=sys.stderr)
        return 1
    text = markdown(report)
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(report, indent=2) + "\n")
    if args.markdown:
        pathlib.Path(args.markdown).write_text(text)
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
