"""Merge Manager — prepare PRs to develop; never auto-merge."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Protocol

from am_dev_agent.worker.cli_env import scrub_cli_env
from am_dev_agent.adapters.coding.stream_detail import diff_stats
from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.progress import build_progress, work_sessions
from am_dev_agent.adapters.workflow.summary import build_summary, render_markdown, summary_block, with_summary
from am_dev_agent.adapters.workflow.stages import default_specs
from am_dev_agent.adapters.change_tracker.overlap import OverlapClass, classify_overlap
from am_dev_agent.adapters.change_tracker.tracker import ChangeSet, ChangeTracker
from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.coding.op_marker import op_live, op_note, protected_branches
from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.repo_lease.memory import RepoLeasePort
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.work_store.port import WorkItemStorePort
from am_dev_agent.adapters.workflow.service import merge_gate_satisfied, notify_event
from am_dev_agent.shared.config import env, execution_mode, prod_branches
from am_dev_agent.shared.errors import BadRequestError, ConflictError, NotFoundError
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("merge")

# A worker may push the session branch in these statuses: no rebase then.
_WORKER_STATUSES = frozenset({"queued", "running", "waiting_for_user"})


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


class GhPrOpener:
    """Real PR opener via `gh pr create` (never merges)."""

    def open_pr(
        self,
        *,
        repo: str,
        branch: str,
        title: str,
        body: str,
        base: str = "develop",
    ) -> str:
        import subprocess

        full_repo = repo if "/" in repo else f"AM-Portfolio/{repo}"
        proc = subprocess.run(
            [
                "gh", "pr", "create",
                "--repo", full_repo,
                "--head", branch,
                "--base", base,
                "--title", title,
                "--body", body,
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if proc.returncode != 0 and "already exists" in (proc.stderr or ""):
            url = self._update_summary(full_repo, branch, body)
            if url:
                return url
        if proc.returncode != 0:
            raise BadRequestError(
                f"gh pr create failed ({full_repo} {branch}->{base}): {(proc.stderr or proc.stdout).strip()[:200]}"
            )
        return proc.stdout.strip().splitlines()[-1].strip()

    def _update_summary(self, repo: str, branch: str, body: str) -> str | None:
        """Replace only our block in an open PR; what people wrote stays."""
        import json
        import subprocess

        block = summary_block(body)
        if block is None:
            return None

        def _gh(*args: str) -> Any:
            return subprocess.run(
                ["gh", "pr", *args, "--repo", repo],
                capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
            )

        view = _gh("view", branch, "--json", "body,url")
        if view.returncode != 0:
            return None
        current = json.loads(view.stdout)
        try:
            edited = _gh("edit", branch, "--body", with_summary(current.get("body") or "", block))
        except subprocess.TimeoutExpired:
            log.warning("pr summary not updated %s %s: timed out", repo, branch)
            return current.get("url")
        if edited.returncode != 0:
            log.warning("pr summary not updated %s %s: %s", repo, branch, edited.stderr.strip()[:200])
        return current.get("url")


def build_pr_opener() -> PrOpener:
    if (env("DEV_AGENT_PR_MODE", "stub") or "").strip().lower() == "github":
        return GhPrOpener()
    return StubPrOpener()


@dataclass
class MergeManager:
    store: MemorySessionStore
    tracker: ChangeTracker
    worktrees: GitWorktreeManager
    pr_opener: PrOpener
    lease: RepoLeasePort | None = None
    on_peer_rebase_required: Callable[[CodingSession, CodingSession], None] | None = None
    dispatcher: Any = None  # DispatcherPort for remote ops; built on first use when None
    work_store: WorkItemStorePort | None = None
    clock: Callable[[], float] = time.time

    def refresh_changes(self, session: CodingSession) -> CodingSession:
        if execution_mode() == "remote":
            # The API has no checkout: the worker (or the rebase op) patches these sets.
            return session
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

    def _add_summary(self, session: CodingSession, body: str) -> str:
        """The stage table for the PR. A summary that cannot be built never blocks it."""
        if self.work_store is None or not session.work_id:
            return body
        try:
            item = self.work_store.get(session.work_id)
            sessions = work_sessions(item, self.store, self.store.get)
            sessions[session.id] = session
            progress = build_progress(item, sessions, WorkflowEngine(default_specs()))
            against = (
                diff_stats(session.worktree_path, session.base_sha, scrub_cli_env(dict(os.environ)))
                if session.worktree_path else {}
            )
            return with_summary(body, render_markdown(build_summary(progress, against_target=against)))
        except Exception:  # noqa: BLE001
            log.exception("pr summary failed session_id=%s", session.id)
            return body

    def enqueue(self, session_id: str) -> CodingSession:
        session = self.store.get(session_id)
        if session is None:
            raise NotFoundError("not found")
        if not session.repo:
            raise BadRequestError("repo required to enter merge queue")
        if session.status == "cancelled":
            raise BadRequestError("cancelled session cannot enter merge queue")
        stored_updated_at = session.updated_at  # before anything below moves it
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

        # A store may hand out copies (Postgres): every change below goes through patch.
        before = session.status
        # Review + requiredChecks gate (Phase D)
        if "checks_failed" in session.flags:
            self._refuse(session.id, before, "checks_failed")
            log.warning("merge enqueue blocked checks_failed session_id=%s", session_id)
            raise BadRequestError(
                "requiredChecks failed — fix and clear checks_failed before merge queue"
            )
        if self.work_store is not None and session.work_id:
            item = self.work_store.get(session.work_id)
            if item is None:
                raise BadRequestError(f"work item not found for session: {session.work_id}")
            ok, reason = merge_gate_satisfied(item)
            if not ok:
                self._refuse(session.id, before, "review", f"work_gate: {reason}")
                log.warning("merge enqueue blocked work_gate session_id=%s: %s", session_id, reason)
                raise BadRequestError(reason or "work item gate not satisfied")
        elif "review_complete" not in session.flags and session.session_policy.phase not in {
            "review",
            "merge",
        }:
            # Legacy sessions without a work_id: soft gate unless review_complete/phase=review.
            if "skip_review_gate" not in session.flags:
                self._refuse(
                    session.id, before, "review",
                    "review_gate: set phase=review or flag review_complete before PR",
                )
                log.warning(
                    "merge enqueue blocked review_gate session_id=%s phase=%s",
                    session_id,
                    session.session_policy.phase,
                )
                raise BadRequestError(
                    "review gate: complete review phase (flag review_complete) "
                    "or set phase=review before merge queue"
                )

        previous = session.merge_state
        loaded = self._change_sets(session)

        def claim(current: CodingSession) -> tuple[dict[str, Any], list[str]]:
            if current.status != before:
                raise BadRequestError(f"session is now {current.status}: retry")
            return {"status": "coding_done", "merge_state": "merge_queued"}, ["entered merge queue"]

        # Saved before the PR opens, so a peer entering meanwhile sees this one queued.
        session = replace(self._update(session.id, claim))
        try:
            return self._open_queued(session, loaded, stored_updated_at)
        except Exception:
            self._update(
                session.id,
                lambda c: ({"merge_state": previous} if c.merge_state == "merge_queued" else {}, []),
            )
            raise

    def _open_queued(
        self, session: CodingSession, loaded: dict[str, list[str]], stored_updated_at: float
    ) -> CodingSession:
        """Block on peers or open the PR for a session that holds its merge_queued slot."""
        session_id = session.id
        notes: list[str] = []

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
                peer = self._require_rebase(
                    peer,
                    f"rebase_required: peer {session.id} entered merge queue with hard conflict",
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
                notes.append(f"blocked_on_peers: {blockers}")
                log.warning(
                    "merge enqueue blocked_on_peers session_id=%s blockers=%s",
                    session_id,
                    blockers,
                )
                return self._save_queue_state(
                    session, loaded, notes,
                    merge_state="blocked_on_peers", peer_blockers=blockers,
                )

        title = f"[dev-agent] {session.task[:72]}"
        body = (
            f"Backend: {session.backend}\n"
            f"Session: {session.id}\n"
            f"Worktree: {session.worktree_path}\n"
            f"Overlap: {overlaps}\n"
            f"Soft: {len(soft)} Hard: {len(hard)}\n"
            f"\nHuman merge only — agent must not merge.\n"
        )
        body = self._add_summary(session, body)
        if not session.branch:
            raise BadRequestError("session has no branch (worktree missing)")
        url = self.pr_opener.open_pr(
            repo=session.repo,
            branch=session.branch,
            title=title,
            body=body,
            base="develop",
        )
        opened_at = session.pr_opened_at
        if not session.pr_url:  # one it already had is not new, even with no date
            opened_at = opened_at or time.time()
        log.info(
            "github PR opened (human merge only) session_id=%s repo=%s "
            "branch=%s base=develop url=%s",
            session.id,
            session.repo,
            session.branch,
            url,
        )
        notes.append(f"PR opened (human merge): {url}")
        extra: dict[str, Any] = {"pr_opened_at": opened_at}
        if session.source is None:  # an old row is dated by updated_at: do not move it to today
            extra["updated_at"] = stored_updated_at
        session = self._save_queue_state(
            session, loaded, notes, merge_state="awaiting_human_merge", pr_url=url, **extra
        )
        notify_event(
            "pr_raised",
            {
                "sessionId": session.id,
                "workId": session.work_id,
                "repo": session.repo,
                "branch": session.branch,
                "prUrl": url,
            },
        )
        return session

    def _update(
        self,
        session_id: str,
        build: Callable[[CodingSession], tuple[dict[str, Any], list[str]]],
    ) -> CodingSession:
        """Patch from a fresh read, again if the fields it was built from moved meanwhile."""
        for attempt in range(5):
            current = self.store.get(session_id)
            if current is None:
                raise NotFoundError("not found")
            fields, notes = build(current)
            try:
                return self.store.patch(
                    session_id,
                    fields,
                    expect_status=frozenset({current.status}),
                    expect_fields={
                        "merge_state": current.merge_state,
                        "flags": list(current.flags),
                    },
                    append_logs=notes,
                )
            except ConflictError:
                if attempt == 4:
                    raise
        raise AssertionError("unreachable")

    def _refuse(self, session_id: str, before: str, status: str, note: str = "") -> None:
        self._update(
            session_id,
            lambda c: (
                {"status": status} if c.status == before else {},
                [note] if note else [],
            ),
        )

    @staticmethod
    def _change_sets(session: CodingSession) -> dict[str, list[str]]:
        return {
            "changed_files": list(session.changed_files),
            "touched_symbols": list(session.touched_symbols),
            "touched_contracts": list(session.touched_contracts),
        }

    def _save_queue_state(
        self,
        session: CodingSession,
        loaded: dict[str, list[str]],
        notes: list[str],
        **fields: Any,
    ) -> CodingSession:
        """Save the queue outcome, unless the session was cancelled or merged while we worked."""
        # Only what our own scan changed: in remote mode the worker owns these sets.
        scanned = {k: v for k, v in self._change_sets(session).items() if v != loaded[k]}

        def build(current: CodingSession) -> tuple[dict[str, Any], list[str]]:
            if current.status != "cancelled" and current.merge_state != "merged":
                return {**scanned, **fields}, notes
            # An opened PR exists whatever happened to the session: keep its link.
            kept = {"pr_url": fields["pr_url"]} if "pr_url" in fields else {}
            if current.status == "cancelled":
                kept["merge_state"] = None
            why = "cancelled" if current.status == "cancelled" else "merged"
            return kept, [*notes, f"merge state not saved: session {why} meanwhile"]

        return self._update(session.id, build)

    def _require_rebase(self, peer: CodingSession, note: str) -> CodingSession:
        def build(current: CodingSession) -> tuple[dict[str, Any], list[str]]:
            flags = [f for f in current.flags if f != "rebase_required"]
            return {"flags": [*flags, "rebase_required"]}, [note]

        return self._update(peer.id, build)

    def _cleanup_worktree_after_merge(self, session: CodingSession) -> None:
        """Delete session wt-* and release lease — never the main clone."""
        if execution_mode() == "remote":
            # worktree_path is a worker pod path, gone with the pod: nothing local to delete.
            session.worktree_path = None
            if self.lease is not None and session.repo:
                self.lease.release(session.repo, session.id)
            return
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

        if execution_mode() == "remote" and not confirmed:
            raise BadRequestError(
                "remote mode has no local checkout to verify the merge — "
                "merge first, then pass confirmed=true"
            )
        needs_verify = execution_mode() != "remote" and (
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

        session = self.store.patch(
            session.id,
            {"merge_state": "merged", "status": "completed"},
            append_logs=["human merge recorded" + (" (confirmed)" if confirmed else "")],
        )
        log.info(
            "github human_merged session_id=%s confirmed=%s branch=%s "
            "worktree=%s (agent never auto-merges)",
            session_id,
            confirmed,
            session.branch or "-",
            session.worktree_path or "-",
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
            peer = self._require_rebase(
                peer, f"base advanced by {session.id} ({kind.value}) — rebase before merge queue"
            )
            log.info(
                "peer_rebase_required peer=%s from_session=%s overlap=%s",
                peer.id,
                session.id,
                kind.value,
            )
            if self.on_peer_rebase_required:
                self.on_peer_rebase_required(session, peer)

        cleaned = replace(session, logs=[])
        self._cleanup_worktree_after_merge(cleaned)
        return self.store.patch(
            session.id, {"worktree_path": cleaned.worktree_path}, append_logs=cleaned.logs
        )

    def rebase_session(self, session_id: str) -> CodingSession:
        session = self.store.get(session_id)
        if session is None:
            raise NotFoundError("not found")
        if execution_mode() == "remote":
            return self._rebase_remote(session)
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
        loaded = self._change_sets(session)
        rebased = replace(session, base_sha=new_sha)
        self.refresh_changes(rebased)
        scanned = {k: v for k, v in self._change_sets(rebased).items() if v != loaded[k]}
        return self._update(
            session.id,
            lambda c: (
                {
                    "base_sha": new_sha,
                    "flags": [f for f in c.flags if f != "rebase_required"],
                    **scanned,
                },
                [f"rebased onto base; baseSha={new_sha}"],
            ),
        )

    def _rebase_remote(self, session: CodingSession) -> CodingSession:
        """Launch the rebase op Job once; while it runs, a repeat request launches nothing.

        The op marker (op_running / op_seq) is taken with a compare-and-set patch, so of
        several concurrent requests (any replica) exactly one launches. run_op clears it.
        A marker older than OP_STALE_SEC (Job died before clearing it) is taken over; a
        request while the marker is live appends "<op> already running since <ts>".
        """
        if not session.repo or not session.branch:
            raise BadRequestError("session has no pushed branch to rebase")
        if session.branch.casefold() in protected_branches(prod_branches()):
            raise BadRequestError(f"refusing to rebase production branch {session.branch}")
        if session.status in _WORKER_STATUSES:
            raise BadRequestError(
                f"session is {session.status}: a worker owns the branch; rebase after it stops"
            )
        if self._worker_holds_lease(session):
            raise BadRequestError(
                f"session is {session.status} but its worker still holds the repo lease "
                "(it may still be pushing); rebase after the worker has exited"
            )
        now = self.clock()
        if op_live(session, now):
            note = op_note(session)
            log.info("rebase op not launched session_id=%s: %s", session.id, note)
            try:  # visible to the operator (session logs) instead of a silent no-op
                return self.store.patch(session.id, {}, append_logs=[note])
            except Exception:  # noqa: BLE001 - the note is best effort
                return session
        seq = session.op_seq + 1
        try:
            marked = self.store.patch(
                session.id,
                {"op_running": "rebase", "op_seq": seq, "op_started_at": now},
                expect_status=frozenset({session.status}),
                expect_fields={"op_running": session.op_running, "op_seq": session.op_seq},
                append_logs=[f"rebase op #{seq} launched (remote)"],
            )
        except ConflictError:  # another request took the marker (or the status moved)
            current = self.store.get(session.id) or session
            log.info("rebase op not launched (marker taken) session_id=%s", session.id)
            return current
        try:
            self._dispatcher().launch_op("rebase", session.id, attempt=seq)
        except Exception as exc:
            log.error("rebase op launch failed session_id=%s: %s", session.id, exc)
            try:
                self.store.patch(
                    session.id,
                    {"op_running": None, "op_started_at": None,
                     "op_result": {"op": "rebase", "seq": seq, "status": "launch_failed"}},
                    expect_fields={"op_running": "rebase", "op_seq": seq},
                    append_logs=[f"rebase op #{seq} not launched: {type(exc).__name__}"],
                )
            except ConflictError:
                pass
            raise
        log.info("rebase op launched session_id=%s seq=%s", session.id, seq)
        return marked

    def _worker_holds_lease(self, session: CodingSession) -> bool:
        """The repo lease is held by the worker until it has exited (after its last push).

        The spawn queue's running slot is not consulted: its port has no read-only
        check (renew_running would extend it), and the worker frees it before the lease.
        """
        if self.lease is None or not session.repo:
            return False
        return any(o.session_id == session.id for o in self.lease.occupants(session.repo))

    def _dispatcher(self) -> Any:
        if self.dispatcher is None:
            from am_dev_agent.adapters.dispatch.factory import build_dispatcher

            self.dispatcher = build_dispatcher()
        return self.dispatcher
