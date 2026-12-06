#!/usr/bin/env python3
"""
Should an agent sign off its commits in this repo? Ask before committing.

The answer follows the operator's setup-wizard choice (``commit_signoff``):

  auto     sign off only where the target repo's own rules ask for it: a DCO
           bot config, a DCO file, or contributing docs that require
           ``Signed-off-by`` / ``git commit -s`` / the Developer Certificate
           of Origin
  always   every commit carries a sign-off
  never    no commit carries a sign-off

A sign-off certifies the Developer Certificate of Origin for the person whose
git identity is on the commit. The wizard answer is that person's standing
choice; an agent never decides it per commit, and never signs off under an
identity that is not the configured committer.

Usage:
  python3 scripts/commit_policy.py --repo /path/to/product-repo
  python3 scripts/commit_policy.py --repo . --json

Exit codes: 0 sign off, 10 do not sign off, 1 error.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import opsconfig  # noqa: E402

DCO_FILES = [".github/dco.yml", ".github/DCO.yml", "DCO", "DCO.md", "DCO.txt"]
DOC_GLOBS = ["CONTRIBUTING*", ".github/CONTRIBUTING*", "docs/CONTRIBUTING*", ".github/pull_request_template*"]
WORKFLOW_GLOB = ".github/workflows/*.y*ml"
DOC_PATTERN = re.compile(r"signed-off-by|git commit -s\b|--signoff|developer certificate of origin|\bDCO\b",
                         re.IGNORECASE)


def repo_requires_signoff(repo: Path) -> tuple[bool, str]:
    for rel in DCO_FILES:
        if (repo / rel).exists():
            return True, f"{rel} exists"
    for pattern in DOC_GLOBS:
        for f in sorted(repo.glob(pattern)):
            try:
                if f.is_file() and DOC_PATTERN.search(f.read_text(encoding="utf-8", errors="replace")):
                    return True, f"{f.relative_to(repo)} asks for a sign-off"
            except OSError:
                continue
    for f in sorted(repo.glob(WORKFLOW_GLOB)):
        try:
            if re.search(r"\bdco\b", f.read_text(encoding="utf-8", errors="replace"), re.IGNORECASE):
                return True, f"{f.relative_to(repo)} runs a DCO check"
        except OSError:
            continue
    return False, "no DCO rule found in the repo"


def decide(repo: Path, root: Path | None = None) -> dict:
    policy = opsconfig.commit_signoff(root)
    if policy == "always":
        return {"signoff": True, "policy": policy, "reason": "the operator chose always"}
    if policy == "never":
        return {"signoff": False, "policy": policy, "reason": "the operator chose never"}
    needed, why = repo_requires_signoff(repo)
    return {"signoff": needed, "policy": "auto", "reason": why}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Decide whether commits in a repo get a sign-off")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    repo = Path(args.repo).expanduser().resolve()
    if not repo.is_dir():
        print(f"error: {repo} is not a folder", file=sys.stderr)
        return 1
    d = decide(repo)
    if args.json:
        print(json.dumps(d))
    else:
        print(("sign off (git commit -s)" if d["signoff"] else "no sign-off") + f": {d['reason']} [{d['policy']}]")
    return 0 if d["signoff"] else 10


if __name__ == "__main__":
    sys.exit(main())
