#!/usr/bin/env python3
"""vault_tags.py — the `pre-visual-<course>` release tag and its rollback report.

The canonical plan rolls a course revision back "by a ``pre-visual-<course>``
tag plus the journal, matching the existing tag convention".  This module
creates that tag before a course promotion and *reports* what a rollback
would do.

It never performs the destructive part: restoring a course revision means
moving the repository HEAD and rewriting files, which is an explicit,
approved action.  The report names the exact commands so the operator (or
an approved run) can execute them deliberately; nothing here moves a HEAD,
checks out a tree, resets, cleans or deletes anything.

Every Git command runs with an isolated configuration and without touching
the user's global or system Git configuration.
"""
from __future__ import annotations

import os
import re
import subprocess
from typing import Any, Dict, Optional

COURSE_TAG = "pre-visual-{course}"
_COURSE_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")


def _git(vault_root: str, *args: str, timeout: int = 20) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_CONFIG_SYSTEM="/dev/null", GIT_TERMINAL_PROMPT="0")
    result = subprocess.run(["git", "-C", vault_root, *args], env=env,
                            capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(
            f"git {args[0] if args else ''} failed: "
            f"{result.stderr.strip()[:200]}")
    return result.stdout.strip()


def _validate_course(course: str) -> str:
    if not isinstance(course, str) or not _COURSE_RE.fullmatch(course):
        raise ValueError("course must match [A-Za-z0-9._-]{1,64}")
    return course


def tag_name(course: str) -> str:
    return COURSE_TAG.format(course=_validate_course(course))


def _is_git_repo(vault_root: str) -> bool:
    try:
        return _git(vault_root, "rev-parse", "--is-inside-work-tree") == "true"
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return False


def create_pre_visual_tag(vault_root: str, course: str,
                          expected_head: Optional[str] = None) -> Dict[str, Any]:
    """Create the ``pre-visual-<course>`` tag at the current HEAD.

    The tag is never MOVED: an existing tag is reported as it is, so a
    second promotion cannot silently re-point the rollback point.  A dirty
    working tree is refused unless the caller states the expected HEAD,
    because the tag would then not describe the state that is promoted.
    """
    name = tag_name(course)
    if not _is_git_repo(vault_root):
        raise RuntimeError("the vault is not a Git repository")
    head = _git(vault_root, "rev-parse", "HEAD")
    if expected_head is not None and expected_head != head:
        raise RuntimeError(
            f"the vault HEAD moved: {head} != the expected {expected_head}")
    existing = _git(vault_root, "tag", "--list", name)
    if existing:
        existing = _git(vault_root, "rev-parse", "--verify", name + "^{commit}")
        if existing != head:
            return {"tag": name, "created": False, "head": head,
                    "tag_head": existing,
                    "note": "the tag already exists and was NOT moved"}
        return {"tag": name, "created": False, "head": head, "tag_head": existing}
    if expected_head is None:
        status = _git(vault_root, "status", "--porcelain")
        if status:
            raise RuntimeError(
                "the vault working tree has uncommitted changes: the tag "
                "would not describe the promoted state")
    _git(vault_root, "tag", name, head)
    return {"tag": name, "created": True, "head": head, "tag_head": head}


def pre_visual_tag_report(vault_root: str, course: str) -> Dict[str, Any]:
    """What a rollback to the ``pre-visual-<course>`` tag WOULD do.

    Nothing is executed: the report names the exact commands and the
    current state, so the restore stays an explicit, approved action.
    """
    name = tag_name(course)
    if not _is_git_repo(vault_root):
        raise RuntimeError("the vault is not a Git repository")
    head = _git(vault_root, "rev-parse", "HEAD")
    try:
        tag_head = _git(vault_root, "rev-parse", "--verify", name + "^{commit}")
    except RuntimeError:
        return {"tag": name, "exists": False, "head": head,
                "commands": [],
                "note": "no release tag yet; nothing to roll back to"}
    commits = _git(vault_root, "rev-list", "--count", f"{tag_head}..{head}")
    changed = _git(vault_root, "diff", "--name-only", tag_head, head)
    return {
        "tag": name,
        "exists": True,
        "head": head,
        "tag_head": tag_head,
        "commits_after_tag": int(commits or 0),
        "changed_paths": [line for line in changed.splitlines() if line],
        "commands": [
            f"git -C {vault_root} diff --stat {tag_head} {head}",
            f"git -C {vault_root} reset --hard {tag_head}   # approved, destructive",
        ],
        "executed": False,
    }
