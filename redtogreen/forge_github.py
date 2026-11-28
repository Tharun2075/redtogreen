"""GitHubForge: own branches pushed to one allowlisted GitHub repo; PRs, comments and labels via REST.

Same public methods and return shapes as LocalForge. Git work reuses LocalForge's index-only
plumbing on a private clone; the token reaches git through the environment of each git call,
never argv, and every error text is scrubbed of it. Never merges, force-pushes, pushes the base
branch or deletes a branch. Writes are never retried.
"""

from __future__ import annotations

import base64
import json
import os
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from .forge_local import LocalForge
from .guard import BRANCH_PREFIX, check_branch, check_label
from .types import GuardError

API = "https://api.github.com"
WEB = "https://github.com"
TIMEOUT_S = 10
_SLUG = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
_PR = re.compile(r"^PR-([1-9][0-9]{0,9})$")
_SHA = re.compile(r"^[0-9a-f]{7,40}$")

# transport(method, url, headers, body, timeout) -> (status, body bytes)
Transport = Callable[[str, str, dict[str, str], "bytes | None", float], tuple[int, bytes]]


def urllib_transport(method: str, url: str, headers: dict[str, str], body: bytes | None,
                     timeout: float) -> tuple[int, bytes]:
    """Plain stdlib HTTPS call; an HTTP error status is returned, not raised."""
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed https host
            return resp.status, resp.read(1_000_000)
    except urllib.error.HTTPError as err:
        return err.code, err.read(2000)


def repo_slug(spec: str) -> str:
    """'github:owner/name' -> 'owner/name'; anything else is refused."""
    if not spec.startswith("github:") or not _SLUG.match(spec[len("github:"):]):
        raise GuardError(f"not a github repo setting: {spec[:80]!r}")
    return spec[len("github:"):]


def check_repo(spec: str, allowed_repos: Iterable[str]) -> str:
    """Refuse a repo that is not listed in allowed_repos; return its owner/name."""
    slug = repo_slug(spec)
    if spec not in list(allowed_repos):
        raise GuardError(f"repo not in allowed_repos: {spec!r}")
    return slug


def _pr_number(pr: str) -> int:
    m = _PR.match(pr)
    if not m:
        raise ValueError(f"not a PR id: {pr[:40]!r}")
    return int(m.group(1))


class GitHubForge(LocalForge):
    """A forge on one GitHub repo from allowed_repos. Only appends: branches, commits, draft PRs."""

    def __init__(self, repo: str, allowed_repos: Iterable[str], base_branch: str = "main", *,
                 transport: Transport | None = None,
                 reload: Callable[[], Iterable[str]] | None = None) -> None:
        self.allowed = list(allowed_repos)
        self._reload = reload  # re-reads allowed_repos from the config file before each write
        self.spec = repo
        self.slug = check_repo(repo, self.allowed)
        token = os.environ.get("GITHUB_TOKEN", "")
        if not token:
            raise GuardError("GITHUB_TOKEN is not set")
        self._token = token
        self._transport = transport or urllib_transport
        self.base_branch = base_branch
        self.name = self.slug.split("/")[1]
        self.url = f"{WEB}/{self.slug}.git"
        self._work: Path | None = None
        self._lock = None
        self.mirror: Path | None = None  # local bare copy the sandbox reads; refreshed after each push

    def __repr__(self) -> str:
        return f"GitHubForge({self.spec!r})"

    def _scrub(self, text: str) -> str:
        """Remove the token (plain or base64) from any text that may leave this module."""
        for secret in (self._token, self._basic()):
            text = text.replace(secret, "***")
        return text

    def _basic(self) -> str:
        return base64.b64encode(f"x-access-token:{self._token}".encode()).decode()

    def _check(self) -> None:
        """Before every write: re-read allowed_repos; the repo must still be listed."""
        if self._reload is not None:
            try:
                self.allowed = list(self._reload())
            except Exception as e:  # an unreadable config refuses the write
                raise GuardError(f"allowed_repos could not be re-read: {type(e).__name__}") from None
        check_repo(self.spec, self.allowed)

    # git plumbing (LocalForge's index-only steps, pointed at the GitHub remote)

    def _env(self) -> dict[str, str]:
        """git env with the token as an http header for github.com only; never argv."""
        env = super()._env()
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"http.{WEB}/.extraheader",
                   GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {self._basic()}")
        return env

    def _git(self, *args: str, cwd: Path | None = None, data: bytes | None = None) -> str:
        try:
            return super()._git(*args, cwd=cwd, data=data)
        except RuntimeError as err:
            raise RuntimeError(self._scrub(str(err))) from None

    def _clone(self) -> Path:
        """Private working clone of the GitHub repo, made on first use."""
        if self._work is None:
            tmp = Path(tempfile.mkdtemp(prefix="redtogreen-ghforge-"))
            self._git("clone", "--quiet", "--no-checkout", self.url, str(tmp / "w"))
            self._work = tmp / "w"
        return self._work

    def _ref_sha(self, branch: str) -> str | None:
        out = self._git("ls-remote", "--heads", self.url, f"refs/heads/{branch}")
        return out.split()[0] if out else None

    def create_branch(self, name: str, from_sha: str) -> None:
        """Create a new own branch on GitHub at from_sha; an existing branch is never moved."""
        self._check()
        super().create_branch(name, from_sha)
        self._sync()

    def commit(self, branch: str, files: dict[str, bytes], msg: str) -> str:
        """Commit files on top of an own branch and push (fast-forward only); return the sha."""
        self._check()
        return self._sync(super().commit(branch, files, msg))

    def revert(self, branch: str, bad_sha: str, onto_sha: str, msg: str,
               paths: tuple[str, ...], allowlist: list[str] | tuple[str, ...]) -> str:
        """Push a new own branch holding one commit that undoes bad_sha (see LocalForge.revert)."""
        self._check()
        return self._sync(super().revert(branch, bad_sha, onto_sha, msg, paths, allowlist))

    def _sync(self, sha: str = "") -> str:
        """After a push, bring the local mirror up to date so the sandbox can read the new commit."""
        if self.mirror is not None:
            self.fetch_mirror(self.mirror)
        return sha

    # REST

    def _api(self, method: str, path: str, payload: dict | None = None) -> Any:
        """One REST call, 10 s timeout, no retry; any failure is a RuntimeError without the token."""
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "redtogreen",
                   "Authorization": f"Bearer {self._token}", "X-GitHub-Api-Version": "2022-11-28"}
        body = None
        if payload is not None:
            body = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        where = f"GitHub API {method} {path.split('?')[0]}"
        try:
            status, raw = self._transport(method, API + path, headers, body, TIMEOUT_S)
        except (TimeoutError, OSError) as err:
            raise RuntimeError(f"{where} failed: {type(err).__name__}") from None
        if status >= 400:
            try:
                msg = str(json.loads(raw or b"{}").get("message", ""))[:120]
            except (ValueError, AttributeError):
                msg = ""
            raise RuntimeError(self._scrub(f"{where} failed: HTTP {status} {msg}".strip()))
        return json.loads(raw) if raw else None

    def _repo(self, rest: str) -> str:
        return f"/repos/{self.slug}{rest}"

    def open_pr(self, branch: str, title: str, body: str, draft: bool = True) -> str:
        """Open a DRAFT pull request for an existing own branch; return its id PR-n."""
        if draft is not True:
            raise GuardError("only draft pull requests are allowed")
        self._check()
        check_branch(branch, self.base_branch)
        if self._ref_sha(branch) is None:
            raise ValueError(f"branch missing: {branch!r}")
        rec = self._api("POST", self._repo("/pulls"), {
            "title": title, "head": branch, "base": self.base_branch, "body": body, "draft": True})
        return f"PR-{int(rec['number'])}"

    def close_pr(self, pr: str, comment: str) -> None:
        """Close one of our own PRs (redtogreen/ branch in this repo) with a comment."""
        self._check()
        n = _pr_number(pr)
        rec = self._api("GET", self._repo(f"/pulls/{n}"))
        check_branch(rec["head"]["ref"], self.base_branch)
        if (rec["head"].get("repo") or {}).get("full_name") != self.slug:
            raise GuardError(f"{pr} is not from this repo")
        self._api("POST", self._repo(f"/issues/{n}/comments"), {"body": comment})
        self._api("PATCH", self._repo(f"/pulls/{n}"), {"state": "closed"})

    def comment(self, pr_or_sha: str, body: str) -> None:
        """Comment on a PR id, or on a commit sha."""
        self._check()
        if _PR.match(pr_or_sha):
            self._api("POST", self._repo(f"/issues/{_pr_number(pr_or_sha)}/comments"), {"body": body})
        elif _SHA.match(pr_or_sha):
            self._api("POST", self._repo(f"/commits/{pr_or_sha}/comments"), {"body": body})
        else:
            raise ValueError(f"not a PR id or sha: {pr_or_sha[:40]!r}")

    def add_label(self, pr: str, label: str) -> None:
        """Agent side: only labels from the guard's allowed set."""
        self._label(pr, check_label(label))

    def add_label_external(self, pr: str, label: str) -> None:
        """Human side: add any label, e.g. agent:stop; never called by the agent."""
        self._label(pr, label)

    def _label(self, pr: str, label: str) -> None:
        self._check()
        self._api("POST", self._repo(f"/issues/{_pr_number(pr)}/labels"), {"labels": [label]})

    def labels(self, pr: str) -> set[str]:
        """Current labels on a PR, read fresh from GitHub."""
        rows = self._api("GET", self._repo(f"/issues/{_pr_number(pr)}/labels?per_page=100"))
        return {str(r["name"]) for r in rows}

    def prs(self) -> list[dict]:
        """Our own PRs (redtogreen/ branches) in number order, LocalForge record shape."""
        out = []
        for rec in self._api("GET", self._repo("/pulls?state=all&per_page=100")):
            if not str(rec["head"]["ref"]).startswith(BRANCH_PREFIX):
                continue
            n = int(rec["number"])
            comments = self._api("GET", self._repo(f"/issues/{n}/comments?per_page=100"))
            out.append({"id": f"PR-{n}", "branch": rec["head"]["ref"], "base": rec["base"]["ref"],
                        "title": rec["title"], "body": rec.get("body") or "",
                        "draft": bool(rec.get("draft")), "state": rec["state"],
                        "labels": [str(lb["name"]) for lb in rec.get("labels", [])],
                        "comments": [str(c["body"]) for c in comments], "url": rec["html_url"]})
        return sorted(out, key=lambda r: int(r["id"].split("-")[1]))

    def sha_comments(self, sha: str) -> list[str]:
        """Comments left on a commit sha."""
        if not _SHA.match(sha):
            raise ValueError(f"not a sha: {sha[:40]!r}")
        return [str(c["body"]) for c in self._api("GET", self._repo(f"/commits/{sha}/comments"))]

    def completed_runs(self) -> list[dict]:
        """Newest completed Actions runs from this repo's own branches (fork runs dropped), read-only."""
        q = urllib.parse.urlencode({"status": "completed", "per_page": 50})
        rows = self._api("GET", self._repo(f"/actions/runs?{q}")).get("workflow_runs", [])
        rows = [r for r in rows if (r.get("head_repository") or {}).get("full_name") == self.slug]
        return [{"id": int(r["id"]), "branch": str(r.get("head_branch") or ""),
                 "head_sha": str(r["head_sha"]), "conclusion": str(r.get("conclusion") or ""),
                 "html_url": str(r.get("html_url", ""))} for r in rows]

    def fetch_mirror(self, mirror: Path) -> Path:
        """Bring a local bare mirror of the repo up to date (clone on first use); return its path."""
        mirror = Path(mirror)
        if not (mirror / "HEAD").exists():
            mirror.parent.mkdir(parents=True, exist_ok=True)
            self._git("clone", "--quiet", "--bare", self.url, str(mirror))
        self._git("-C", str(mirror), "fetch", "--quiet", "--prune", self.url,
                  "+refs/heads/*:refs/heads/*")
        return mirror
