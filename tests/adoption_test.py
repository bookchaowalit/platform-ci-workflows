"""Tests for scripts/adoption_report.py (G6): build a throwaway platform-ci-workflows history with
release tags and throwaway caller clones, then check what the report counts and how it classifies
each call. The GitHub source runs against a local stub of the REST API.

Usage: python tests/adoption_test.py   (needs PyYAML and git on PATH)
"""

import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "adoption_report.py"
PREFIX = "bookchaowalit/platform-ci-workflows/.github/workflows/"
FAILED = []


def check(name, condition, detail=""):
    print(("PASS  " if condition else "FAIL  ") + name + ("" if condition else f"  ({detail})"))
    if not condition:
        FAILED.append(name)


def git(cwd, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text)


def commit_all(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def make_platform(base):
    """v1.0.0: ci-node + security; v1.1.0: security changes; v1.2.0: ci-node changes."""
    repo = base / "platform"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write(repo / ".github/workflows/ci-node.yml", "name: ci-node\non: workflow_call\n# v1\n")
    write(repo / ".github/workflows/security.yml", "name: security\non: workflow_call\n# v1\n")
    write(repo / ".github/workflows/deploy-x.yml", "name: deploy-x\non:\n  workflow_call:\n    inputs: {}\n")
    write(repo / ".github/workflows/self-test.yml", "name: self-test\non: [push]\n")
    shas = {"v1.0.0": commit_all(repo, "v1.0.0")}
    git(repo, "tag", "v1.0.0")
    write(repo / ".github/workflows/security.yml", "name: security\non: workflow_call\n# v2\n")
    shas["v1.1.0"] = commit_all(repo, "v1.1.0")
    git(repo, "tag", "-a", "v1.1.0", "-m", "annotated tag")
    write(repo / ".github/workflows/ci-node.yml", "name: ci-node\non: workflow_call\n# v3\n")
    shas["v1.2.0"] = commit_all(repo, "v1.2.0")
    git(repo, "tag", "v1.2.0")
    write(repo / "README.md", "after the last release\n")
    shas["untagged"] = commit_all(repo, "untagged commit")
    return repo, shas


def make_clone(base, owner, name, files, local_only=None, origin_head=True, folder=None):
    """A clone whose origin/HEAD commit holds `files`; `local_only` files exist only in the checkout."""
    repo = base / "clones" / (folder or owner) / name
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "remote", "add", "origin", f"git@github.com:{owner}/{name}.git")
    write(repo / "README.md", name)
    for path, text in files.items():
        write(repo / path, text)
    sha = commit_all(repo, "default branch")
    git(repo, "update-ref", "refs/remotes/origin/main", sha)
    if origin_head:
        git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    if local_only:
        git(repo, "checkout", "-q", "-b", "feature")
        for path, text in local_only.items():
            write(repo / path, text)
        commit_all(repo, "unmerged work")
    return repo


def workflow(jobs):
    lines = ["name: CI", "on: [push]", "jobs:"]
    for job_id, body in jobs.items():
        lines.append(f"  {job_id}:")
        lines.extend("    " + line for line in body.splitlines())
    return "\n".join(lines) + "\n"


def run(*args, env=None):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                          env={**os.environ, **(env or {})})


def clone_cases(base, shas):
    make_clone(base, "acme", "app-a", {
        ".github/workflows/ci.yml": workflow({
            "web": f"uses: {PREFIX}ci-node.yml@{shas['v1.0.0']} # v1.0.0\nwith:\n  require-tests: true\n  coverage-threshold: '80'",
            "security": f"uses: {PREFIX}security.yml@{shas['v1.2.0']}\nsecrets: inherit",
            "local": "runs-on: ubuntu-24.04\nsteps:\n  - run: echo hi",
        }),
    }, local_only={".github/workflows/extra.yml": workflow({"x": f"uses: {PREFIX}ci-node.yml@{shas['v1.2.0']}"})})
    app_b = {
        ".github/workflows/ci.yaml": workflow({
            "web": f"uses: {PREFIX}ci-node.yml@{shas['v1.1.0']} # v1.1.0",
            "security": f"uses: {PREFIX}security.yml@{shas['v1.1.0']} # v1.1.0\nsecrets:\n  TOKEN: ${{{{ secrets.T }}}}",
        }),
    }
    make_clone(base, "acme", "app-b", app_b)
    make_clone(base, "acme", "app-b", app_b, folder="second-copy")  # same repository cloned twice
    make_clone(base, "beta", "app-c", {
        ".github/workflows/nightly build.yml": workflow({
            "on": f"uses: {PREFIX}security.yml@{shas['v1.2.0']}",
            "yes": f"uses: {PREFIX}security.yml@{shas['v1.2.0']}",
        }),
        ".github/workflows/ci.yml": workflow({
            "web": f"uses: {PREFIX}ci-node.yml@{'f' * 40}",
            "security": f"uses: {PREFIX}security.yml@v1.2.0",
            "edge1": f"uses: {PREFIX}ci-node.yml@{shas['untagged']}",
            "edge2": f"uses: {PREFIX}ci-node.yml@{shas['untagged']}",
        }),
        ".github/workflows/broken.yml": "jobs: [unclosed\n",
        ".github/workflows/utf16.yml": workflow({"web": f"uses: {PREFIX}ci-node.yml@{shas['v1.2.0']}"}).encode("utf-16"),
    })
    make_clone(base, "beta", "no-origin-head", {".github/workflows/ci.yml": workflow({
        "web": f"uses: {PREFIX}ci-node.yml@{shas['v1.2.0']}"})}, origin_head=False)
    make_clone(base, "bookchaowalit", "platform-ci-workflows", {".github/workflows/self-test.yml": workflow({
        "web": f"uses: {PREFIX}ci-node.yml@{shas['v1.0.0']}"})})


def test_clones(base, platform, shas):
    clone_cases(base, shas)
    out_json, out_md = base / "r.json", base / "r.md"
    result = run("--clones", str(base / "clones"), "--platform-repo", str(platform),
                 "--json", str(out_json), "--markdown", str(out_md))
    check("clones: exits 0", result.returncode == 0, result.stderr)
    if result.returncode != 0:
        return
    report = json.loads(out_json.read_text())
    calls = report["calls"]
    wf = report["workflows"]
    check("latest release is the highest tag", report["latest_release"] == "v1.2.0", report["latest_release"])
    check("only the default-branch commit is read (unmerged extra.yml ignored)",
          not any(c["file"].endswith("extra.yml") for c in calls), [c["file"] for c in calls])
    check("this repository's own workflows are not counted",
          not any(c["repo"] == "bookchaowalit/platform-ci-workflows" for c in calls))
    check("ci-node: 4 repos call it", wf["ci-node.yml"]["repos"] == 4, wf["ci-node.yml"])
    check("security: 3 repos call it", wf["security.yml"]["repos"] == 3, wf["security.yml"])
    spaced = [c for c in calls if c["file"] == ".github/workflows/nightly build.yml"]
    check("a workflow file name with a space is read", len(spaced) == 2, spaced)
    check("job IDs such as on / yes are kept as written", sorted(c["job"] for c in spaced) == ["on", "yes"], spaced)
    check("a reusable workflow with no callers is listed with zero",
          wf.get("deploy-x.yml", {}).get("repos") == 0, wf.get("deploy-x.yml"))
    check("a non-reusable workflow of this repository is not listed", "self-test.yml" not in wf, list(wf))
    by_key = {(c["repo"], c["job"]): c for c in calls}
    a_web = by_key[("acme/app-a", "web")]
    check("a pin is classified by its SHA, not its comment", a_web["release"] == "v1.0.0", a_web)
    check("with: keys are recorded", a_web["with"] == ["coverage-threshold", "require-tests"], a_web["with"])
    check("ci-node at v1.0.0 differs from latest", a_web["file"] == ".github/workflows/ci.yml" and a_web["file_status"] == "differs", a_web)
    check("releases behind is counted", a_web["releases_behind"] == 2, a_web)
    a_sec = by_key[("acme/app-a", "security")]
    check("a pin without a tag comment still resolves", a_sec["release"] == "v1.2.0" and a_sec["file_status"] == "same", a_sec)
    check("secrets: inherit is recorded", a_sec["secrets"] == "inherit", a_sec["secrets"])
    b_sec = by_key[("acme/app-b", "security")]
    check("an older tag whose file equals latest counts as current",
          b_sec["release"] == "v1.1.0" and b_sec["releases_behind"] == 1 and b_sec["file_status"] == "same", b_sec)
    check("named secrets are recorded", b_sec["secrets"] == ["TOKEN"], b_sec["secrets"])
    check(".yaml workflow files are read", by_key[("acme/app-b", "web")]["file"] == ".github/workflows/ci.yaml")
    c_web = by_key[("beta/app-c", "web")]
    check("a SHA missing from this repository is unknown",
          c_web["release"] is None and c_web["file_status"] == "unknown", c_web)
    c_sec = by_key[("beta/app-c", "security")]
    check("a tag ref resolves to its commit", c_sec["sha"] == shas["v1.2.0"] and c_sec["release"] == "v1.2.0", c_sec)
    skipped = {(s["repo"], s.get("file")): s["reason"] for s in report["skipped"]}
    check("invalid YAML is reported, not dropped", ("beta/app-c", ".github/workflows/broken.yml") in skipped, skipped)
    check("a workflow that is not UTF-8 is skipped, not fatal",
          skipped.get(("beta/app-c", ".github/workflows/utf16.yml")) == "not UTF-8 text", skipped)
    check("untagged pins: repositories and calls are counted apart",
          wf["ci-node.yml"]["repos_untagged"] == 1 and wf["ci-node.yml"]["untagged_calls"] == 2, wf["ci-node.yml"])
    dup = [s["reason"] for s in report["skipped"] if s["repo"] == "acme/app-b"]
    check("a second clone of a repository is reported as a duplicate only",
          len(dup) == 1 and dup[0].startswith("duplicate clone") and "snapshot" not in dup[0], dup)
    check("a clone without origin/HEAD falls back to origin/main",
          any(c["repo"] == "beta/no-origin-head" for c in calls), [c["repo"] for c in calls])
    check("ci-node: one repo on the latest tag", wf["ci-node.yml"]["repos_on_latest_tag"] == 1, wf["ci-node.yml"])
    check("ci-node: two repos run an older file", wf["ci-node.yml"]["repos_file_differs"] == 2, wf["ci-node.yml"])
    check("ci-node: one repo has an unknown pin", wf["ci-node.yml"]["repos_unknown"] == 1, wf["ci-node.yml"])
    check("security: every repo runs the latest file", wf["security.yml"]["repos_file_same"] == 3, wf["security.yml"])
    check("security calls counted once per job (no duplicates)", wf["security.yml"]["calls"] == 5, wf["security.yml"])
    md = out_md.read_text()
    check("markdown has the summary table", "| `ci-node.yml` | 4 |" in md, md[:400])
    check("markdown lists callers running an older file", "acme/app-a" in md and "differs" in md.lower())
    check("markdown is also printed", "| workflow |" in result.stdout)


def head_sha(repo, branch):
    return hashlib.sha1(f"{repo}@{branch}".encode()).hexdigest()


class Stub(BaseHTTPRequestHandler):
    files = {}
    seen = []
    refs = []
    failing = {"acme/app-a"}

    def log_message(self, *args):
        pass

    def send(self, code, body, headers=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        Stub.seen.append((url.path, self.headers.get("Authorization")))
        host = f"http://{self.headers['Host']}"
        if url.path == "/user":
            return self.send(200, {"login": "someone-else"})
        if url.path == "/orgs/acme/repos":
            if query.get("page") == ["2"]:
                return self.send(200, [{"full_name": "acme/svc", "default_branch": "trunk", "archived": False, "fork": False, "private": False}])
            return self.send(200, [
                {"full_name": "acme/web", "default_branch": "main", "archived": False, "fork": False, "private": False},
                {"full_name": "acme/old", "default_branch": "main", "archived": True, "fork": False},
                {"full_name": "acme/empty", "default_branch": "main", "archived": False, "fork": False, "private": False},
                {"full_name": "acme/secret", "default_branch": "main", "archived": False, "fork": False, "private": True},
                {"full_name": "acme/app-b", "default_branch": "main", "archived": False, "fork": False, "private": False},
                {"full_name": "acme/app-a", "default_branch": "main", "archived": False, "fork": False, "private": False},
            ], {"Link": f'<{host}/orgs/acme/repos?per_page=100&page=2>; rel="next"'})
        if url.path.startswith("/repos/") and "/branches/" in url.path:
            repo = "/".join(url.path.split("/")[2:4])
            if repo in Stub.failing:
                return self.send(500, {"message": "boom"})
            branch = url.path.split("/branches/", 1)[1]
            return self.send(200, {"name": branch, "commit": {"sha": head_sha(repo, branch)}})
        if url.path.startswith("/repos/") and "/contents/" in url.path:
            repo = "/".join(url.path.split("/")[2:4])
            path = url.path.split("/contents/", 1)[1]
            ref = query.get("ref", [""])[0]
            Stub.refs.append(ref)
            key = next((k for k in Stub.files if k[0] == repo and head_sha(*k) == ref), None)
            if key is None and path != ".github/workflows":
                return self.send(404, {"message": "No commit found for the ref"})
            if path == ".github/workflows":
                if key not in Stub.files:
                    return self.send(404, {"message": "Not Found"})
                return self.send(200, [{"type": "file", "name": n, "path": f".github/workflows/{n}"} for n in Stub.files[key]]
                                 + [{"type": "dir", "name": "sub", "path": ".github/workflows/sub"}])
            name = path.rsplit("/", 1)[1]
            if self.headers.get("Accept") != "application/vnd.github.raw+json":
                return self.send(415, {"message": "raw media type expected"})
            return self.send(200, Stub.files[key][name].encode())
        return self.send(404, {"message": "Not Found"})


def test_github(base, platform, shas):
    Stub.files = {
        ("acme/web", "main"): {"ci.yml": workflow({"web": f"uses: {PREFIX}ci-node.yml@{shas['v1.2.0']} # v1.2.0"}),
                               "notes.txt": "not a workflow"},
        ("acme/svc", "trunk"): {"ci.yml": workflow({"sec": f"uses: {PREFIX}security.yml@{shas['v1.0.0']} # v1.0.0"})},
        ("acme/secret", "main"): {"ci.yml": workflow({"web": f"uses: {PREFIX}ci-node.yml@{shas['v1.2.0']}"})},
        ("acme/app-b", "main"): {"ci.yml": workflow({"web": f"uses: {PREFIX}ci-node.yml@{shas['v1.2.0']} # v1.2.0"})},
    }
    server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        out_json = base / "gh.json"
        result = run("--github", "acme", "--platform-repo", str(platform), "--json", str(out_json),
                     env={"GITHUB_API_URL": f"http://127.0.0.1:{server.server_port}", "GITHUB_TOKEN": "test-token"})
        check("github: exits 0", result.returncode == 0, result.stderr)
        if result.returncode != 0:
            return
        report = json.loads(out_json.read_text())
        repos = sorted({c["repo"] for c in report["calls"]})
        check("github: pages are followed and the default branch is used",
              repos == ["acme/app-b", "acme/secret", "acme/svc", "acme/web"], repos)
        check("github: archived repositories are skipped and counted", report["archived_skipped"] == 1, report.get("archived_skipped"))
        check("github: a repository without workflows is scanned, not an error",
              report["scanned_repos"] == 5 and [s["repo"] for s in report["skipped"]] == ["acme/app-a"],
              (report["scanned_repos"], report["skipped"]))
        check("github: files are read at the branch's commit SHA, never the branch name",
              Stub.refs and all(len(ref) == 40 for ref in Stub.refs), Stub.refs)
        public = run("--github", "acme", "--platform-repo", str(platform), "--public-only", "--json", str(base / "pub.json"),
                     env={"GITHUB_API_URL": f"http://127.0.0.1:{server.server_port}", "GITHUB_TOKEN": "test-token"})
        pub = json.loads((base / "pub.json").read_text())
        check("--public-only leaves private repositories out of every output",
              public.returncode == 0 and "acme/secret" not in (base / "pub.json").read_text() + public.stdout
              and pub["private_skipped"] == 1, (public.returncode, pub.get("private_skipped")))
        both = run("--clones", str(base / "clones"), "--github", "acme", "--platform-repo", str(platform),
                   "--json", str(base / "both.json"),
                   env={"GITHUB_API_URL": f"http://127.0.0.1:{server.server_port}", "GITHUB_TOKEN": "test-token"})
        merged = json.loads((base / "both.json").read_text())
        b_calls = [c for c in merged["calls"] if c["repo"] == "acme/app-b"]
        check("a repository in both sources is counted once, from GitHub",
              both.returncode == 0 and len(b_calls) == 1 and b_calls[0]["release"] == "v1.2.0", b_calls)
        a_calls = [c for c in merged["calls"] if c["repo"] == "acme/app-a"]
        a_notes = [s["reason"] for s in merged["skipped"] if s["repo"] == "acme/app-a"]
        check("a GitHub read failure keeps the clone data and says so",
              len(a_calls) == 2 and len(a_notes) == 1 and "clone snapshot" in a_notes[0], (a_calls, a_notes))
        check("github: the token is sent", all(auth == "Bearer test-token" for _, auth in Stub.seen))
        check("github: the token never reaches the report", "test-token" not in out_json.read_text() + result.stdout + result.stderr)
        svc = [c for c in report["calls"] if c["repo"] == "acme/svc"][0]
        check("github: security at v1.0.0 differs from latest", svc["file_status"] == "differs" and svc["releases_behind"] == 2, svc)
    finally:
        server.shutdown()


def test_usage(base, platform):
    result = run("--platform-repo", str(platform))
    check("usage: a source is required", result.returncode == 2, result.returncode)
    result = run("--clones", str(base / "clones"), "--public-only", "--platform-repo", str(platform))
    check("usage: --public-only with --clones is refused", result.returncode == 2 and "clone" in result.stderr, result.stderr)
    result = run("--github", "acme", "--platform-repo", str(platform), env={"GITHUB_TOKEN": "", "GH_TOKEN": "",
                 "GITHUB_API_URL": "http://127.0.0.1:9"})
    check("github: an unreachable API fails loudly", result.returncode == 1 and "acme" in result.stderr, result.stderr)
    shallow = base / "notags"
    shallow.mkdir()
    git(shallow, "init", "-q")
    result = run("--clones", str(base / "clones"), "--platform-repo", str(shallow))
    check("a platform repository without release tags is an error", result.returncode == 1 and "tag" in result.stderr, result.stderr)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(tmp)
        platform, shas = make_platform(base)
        test_clones(base, platform, shas)
        test_github(base, platform, shas)
        test_usage(base, platform)
    if FAILED:
        print(f"\n{len(FAILED)} adoption case(s) failed")
        sys.exit(1)
    print("\nall adoption cases passed")


if __name__ == "__main__":
    main()
