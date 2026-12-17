"""Merge Manager — prepare PRs to develop; never auto-merge."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from am_dev_agent.adapters.change_tracker.overlap import OverlapClass, classify_overlap
from am_dev_agent.adapters.change_tracker.tracker import ChangeSet, ChangeTracker
from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.repo_lease.memory import RepoLeasePort
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.shared.errors import BadRequestError, NotFoundError
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("merge")


class PrOpener(Protocol):
    def open_pr(
        self,
        *,
        repo: str,
        branch: str,
        title: str,
        body: str,
        base: str = "develop",
    ) -> str: ...


@dataclass
class StubPrOpener:
    """Local/dev opener — returns a synthetic URL; never merges."""

    opened: list[dict[str, Any]] = field(default_factory=list)

    def open_pr(
        self,
        *,
        repo: str,
        branch: str,
        title: str,
        body: str,
        base: str = "develop",
    ) -> str:
        url = f"https://github.com/AM-Portfolio/{repo}/pull/stub-{branch.replace('/', '-')}"
        self.opened.append(
            {
                "repo": repo,
                "branch": branch,
                "title": title,
                "body": body,
                "base": base,
                "url": url,
                "merged": False,
            }
        )
        log.info(
            "github open_pr stub repo=%s branch=%s base=%s title=%s url=%s merged=false",
            repo,
            branch,
            base,
            title[:80],
            url,
        )
        return url


@dataclass
class MergeManager:
    store: MemorySessionStore
    tracker: ChangeTracker
    worktrees: GitWorktreeManager
    pr_opener: PrOpener
    lease: RepoLeasePort | None = None
    on_peer_rebase_required: Callable[[CodingSession, CodingSession], None] | None = None

    def refresh_changes(self, session: CodingSession) -> CodingSession:
        cs = self.tracker.scan(
            worktree_path=session.worktree_path, base_sha=session.base_sha
        )
        # Prefer live git scan when it finds anything; otherwise keep annotated sets
        # (dry worktrees / tests / operator-supplied change hints).
        if cs.files or cs.symbols or cs.contracts:
            session.changed_files = list(cs.files)
            session.touched_symbols = list(cs.symbols)
            session.touched_contracts = list(cs.contracts)
        sample = list(cs.files)[:5]
        log.info(
            "change_scan session_id=%s worktree=%s base_sha=%s files=%s "
            "symbols=%s contracts=%s sample=%s",
            session.id,
            session.worktree_path or "-",
            (session.base_sha or "-")[:12],
            len(cs.files),
            len(cs.symbols),
            len(cs.contracts),
            sample,
        )
        session.updated_at = time.time()
        return session

    def _active_peers(self, session: CodingSession) -> list[CodingSession]:
        if not session.repo:
            return []
        peers: list[CodingSession] = []
        for other in self.store.list(limit=200):
            if other.id == session.id:
                continue
            if other.repo != session.repo:
                continue
            if other.status in {"cancelled", "unavailable"}:
                continue
            if other.merge_state == "merged":
                continue
            peers.append(other)
        return peers

    def overlap_vs_peers(
        self, session: CodingSession
    ) -> list[dict[str, Any]]:
        self.refresh_changes(session)
        a = ChangeSet(
            files=session.changed_files,
            symbols=session.touched_symbols,
            contracts=session.touched_contracts,
        )
        rows: list[dict[str, Any]] = []
        for peer in self._active_peers(session):
            self.refresh_changes(peer)
            b = ChangeSet(
                files=peer.changed_files,
                symbols=peer.touched_symbols,
                contracts=peer.touched_contracts,
            )
            kind = classify_overlap(a, b)
            rows.append(
                {
                    "peerSessionId": peer.id,
                    "overlap": kind.value,
                    "peerStatus": peer.status,
                    "peerMergeState": peer.merge_state,
                }
            )
        return rows

    def enqueue(self, session_id: str) -> CodingSession:
        session = self.store.get(session_id)
        if session is None:
            raise NotFoundError("not found")
        if not session.repo:
            raise BadRequestError("repo required to enter merge queue")
        if session.status == "cancelled":
            raise BadRequestError("cancelled session cannot enter merge queue")
        log.info(
            "merge enqueue start session_id=%s repo=%s branch=%s worktree=%s "
            "phase=%s flags=%s",
            session_id,
            session.repo,
            session.branch or "-",
            session.worktree_path or "-",
            session.session_policy.phase,
            session.flags,
        )

        # Review + requiredChecks gate (Phase D)
        if "checks_failed" in session.flags:
            session.status = "checks_failed"
            log.warning("merge enqueue blocked checks_failed session_id=%s", session_id)
            raise BadRequestError(
                "requiredChecks failed — fix and clear checks_failed before merge queue"
            )
        if "review_complete" not in session.flags and session.session_policy.phase not in {
            "review",
            "merge",
        }:
            # Soft gate: allow if operator already marked review_complete; else require
            # explicit review phase or review_complete flag.
            if "skip_review_gate" not in session.flags:
                session.status = "review"
                session.logs.append(
                    "review_gate: set phase=review or flag review_complete before PR"
                )
                session.updated_at = time.time()
                log.warning(
                    "merge enqueue blocked review_gate session_id=%s phase=%s",
                    session_id,
                    session.session_policy.phase,
                )
                raise BadRequestError(
                    "review gate: complete review phase (flag review_complete) "
                    "or set phase=review before merge queue"
                )

        session.status = "coding_done"
        session.merge_state = "merge_queued"
        session.updated_at = time.time()
        session.logs.append("entered merge queue")

        overlaps = self.overlap_vs_peers(session)
        hard = [o for o in overlaps if o["overlap"] == OverlapClass.hard_conflict.value]
        soft = [o for o in overlaps if o["overlap"] == OverlapClass.soft_overlap.value]
        log.info(
            "merge enqueue overlaps session_id=%s hard=%s soft=%s peers=%s",
            session_id,
            len(hard),
            len(soft),
            len(overlaps),
        )

        for o in hard:
            peer = self.store.get(o["peerSessionId"])
            if peer is None:
                continue
            if "rebase_required" not in peer.flags:
                peer.flags.append("rebase_required")
                peer.updated_at = time.time()
                peer.logs.append(
                    f"rebase_required: peer {session.id} entered merge queue with hard conflict"
                )
                log.info(
                    "peer_rebase_required peer=%s from_session=%s overlap=%s",
                    peer.id,
                    session.id,
                    o["overlap"],
                )
                if self.on_peer_rebase_required:
                    self.on_peer_rebase_required(session, peer)

        if hard:
            # Still allow PR if peers are not yet in merge_queue themselves
            peer_in_queue = [
                o
                for o in hard
                if (self.store.get(o["peerSessionId"]) or session).merge_state
                in {"merge_queued", "awaiting_human_merge", "blocked_on_peers"}
            ]
            # If another peer is already waiting for human merge, block this one
            blockers = [
                o["peerSessionId"]
                for o in hard
                if (p := self.store.get(o["peerSessionId"]))
                and p.merge_state in {"awaiting_human_merge", "merge_queued"}
                and p.id != session.id
                and p.created_at < session.created_at
            ]
            if blockers:
                session.merge_state = "blocked_on_peers"
                session.peer_blockers = blockers
                session.logs.append(f"blocked_on_peers: {blockers}")
                log.warning(
                    "merge enqueue blocked_on_peers session_id=%s blockers=%s",
                    session_id,
                    blockers,
                )
                return session

        title = f"[dev-agent] {session.task[:72]}"
        body = (
            f"Backend: {session.backend}\n"
            f"Session: {session.id}\n"
            f"Worktree: {session.worktree_path}\n"
            f"Overlap: {overlaps}\n"
            f"Soft: {len(soft)} Hard: {len(hard)}\n"
            f"\nHuman merge only — agent must not merge.\n"
        )
        if not session.branch:
            raise BadRequestError("session has no branch (worktree missing)")
        url = self.pr_opener.open_pr(
            repo=session.repo,
            branch=session.branch,
            title=title,
            body=body,
            base="develop",
        )
        session.pr_url = url
        session.merge_state = "awaiting_human_merge"
        log.info(
            "github PR opened (human merge only) session_id=%s repo=%s "
            "branch=%s base=develop url=%s",
            session.id,
            session.repo,
            session.branch,
            url,
        )
        session.logs.append(f"PR opened (human merge): {url}")
        session.updated_at = time.time()
        return session

    def _cleanup_worktree_after_merge(self, session: CodingSession) -> None:
        """Delete session wt-* and release lease — never the main clone."""
        shared = any(
            o.id != session.id
            and o.worktree_path
            and o.worktree_path == session.worktree_path
            and o.status in {"queued", "running", "waiting_for_user"}
            for o in self.store.list(limit=200)
        )
        if session.worktree_path and shared:
            session.logs.append("worktree kept (in use by another live session)")
            session.worktree_path = None
        elif session.worktree_path and session.repo_root:
            try:
                self.worktrees.remove(
                    repo_root=session.repo_root, worktree_path=session.worktree_path
                )
                session.logs.append("worktree_cleaned_after_merge")
            except Exception as exc:  # noqa: BLE001 — best-effort cleanup
                session.logs.append(f"worktree cleanup warning: {exc}")
            session.worktree_path = None
        if self.lease is not None and session.repo:
            self.lease.release(session.repo, session.id)

    def mark_human_merged(
        self, session_id: str, *, confirmed: bool = False
    ) -> CodingSession:
        """Operator records human merge; verify or confirm, then reclaim worktree."""
        session = self.store.get(session_id)
        if session is None:
            raise NotFoundError("not found")

        needs_verify = (
            self.worktrees.enabled
            and bool(session.branch)
            and bool(session.repo_root)
            and session.base_sha not in {None, "dry-run", "dry-run-rebased"}
        )
        if needs_verify and not confirmed:
            merged = self.worktrees.is_branch_merged_into_base(
                repo_root=session.repo_root or "",
                branch=session.branch or "",
            )
            if not merged:
                raise BadRequestError(
                    "branch tip not reachable from base — merge first, "
                    "or pass confirmed=true to force worktree cleanup"
                )

        session.merge_state = "merged"
        session.status = "completed"
        session.updated_at = time.time()
        log.info(
            "github human_merged session_id=%s confirmed=%s branch=%s "
            "worktree=%s (agent never auto-merges)",
            session_id,
            confirmed,
            session.branch or "-",
            session.worktree_path or "-",
        )
        session.logs.append(
            "human merge recorded"
            + (" (confirmed)" if confirmed else "")
        )

        for peer in self._active_peers(session):
            a = ChangeSet(
                files=session.changed_files,
                symbols=session.touched_symbols,
                contracts=session.touched_contracts,
            )
            b = ChangeSet(
                files=peer.changed_files,
                symbols=peer.touched_symbols,
                contracts=peer.touched_contracts,
            )
            kind = classify_overlap(a, b)
            if kind == OverlapClass.independent:
                continue
            if "rebase_required" not in peer.flags:
                peer.flags.append("rebase_required")
            peer.updated_at = time.time()
            peer.logs.append(
                f"base advanced by {session.id} ({kind.value}) — rebase before merge queue"
            )
            log.info(
                "peer_rebase_required peer=%s from_session=%s overlap=%s",
                peer.id,
                session.id,
                kind.value,
            )
            if self.on_peer_rebase_required:
                self.on_peer_rebase_required(session, peer)

        self._cleanup_worktree_after_merge(session)
        session.updated_at = time.time()
        return session

    def rebase_session(self, session_id: str) -> CodingSession:
        session = self.store.get(session_id)
        if session is None:
            raise NotFoundError("not found")
        if not session.worktree_path or not session.repo_root:
            raise BadRequestError("no worktree to rebase")
        log.info(
            "rebase_session session_id=%s worktree=%s repo_root=%s",
            session_id,
            session.worktree_path,
            session.repo_root,
        )
        new_sha = self.worktrees.rebase_onto_base(
            worktree_path=session.worktree_path, repo_root=session.repo_root
        )
        session.base_sha = new_sha
        if "rebase_required" in session.flags:
            session.flags = [f for f in session.flags if f != "rebase_required"]
        session.updated_at = time.time()
        session.logs.append(f"rebased onto base; baseSha={new_sha}")
        self.refresh_changes(session)
        return session
