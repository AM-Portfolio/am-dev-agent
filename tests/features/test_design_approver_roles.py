"""Only approver roles decide a design, on every way in (DESIGN: approver roles only)."""

from __future__ import annotations

import base64
import json

import pytest

from am_dev_agent.adapters.notifications import sign_action_token
from tests.features.test_plan_approval_api import _phases, world  # noqa: F401

NOT_APPROVERS = ["dev-agent-operator", "jarvis-operator", "am-ops", "jarvis-viewer"]
APPROVERS = ["jarvis-approver", "jarvis-admin", "jarvis-prod-approver", "am-admin"]


def _hdr(role: str, user: str = "alice") -> dict[str, str]:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return {"Authorization": f'Bearer {enc({"alg": "none"})}.{enc({"sub": user, "roles": [role]})}.'}


def _approve(client, plan, role):
    return client.post(f"/api/v1/dev-agent/sessions/{plan.id}/approve", headers=_hdr(role))


def _changes(client, plan, role):
    return client.post(f"/api/v1/dev-agent/work/{plan.work_id}/design/changes",
                       json={"feedback": "smaller"}, headers=_hdr(role))


def _skip(client, plan, stage, role):
    return client.post(f"/api/v1/dev-agent/work/{plan.work_id}/skip",
                       json={"stage": stage, "reason": "x"}, headers=_hdr(role))


def _untouched(reg, plan) -> bool:
    item = reg.work_store.get(plan.work_id)
    return (_phases(reg) == ["plan"] and item.plan_approved_by is None
            and item.stages["plan"].status == "passed" and item.stages["implement"].status == "pending")


@pytest.mark.parametrize("role", NOT_APPROVERS)
def test_non_approver_cannot_decide_a_design(world, role):  # noqa: F811
    client, reg, plan, _ = world
    assert _approve(client, plan, role).status_code == 403
    assert _changes(client, plan, role).status_code == 403
    # skipping plan or implement would open code writing without an approval
    for stage in ("plan", "implement"):
        assert _skip(client, plan, stage, role).status_code == 403
    assert _untouched(reg, plan)


@pytest.mark.parametrize("role", APPROVERS)
def test_approver_approves(world, role):  # noqa: F811
    client, reg, plan, _ = world
    assert _approve(client, plan, role).status_code == 200
    assert reg.work_store.get(plan.work_id).plan_approved_by == "human:alice"


@pytest.mark.parametrize("role", APPROVERS)
def test_approver_asks_for_changes(world, role):  # noqa: F811
    client, reg, plan, _ = world
    assert _changes(client, plan, role).status_code == 200
    assert reg.work_store.get(plan.work_id).stages["plan"].status == "pending"


def test_operator_still_skips_other_stages(world):  # noqa: F811
    client, _, plan, _ = world
    assert _approve(client, plan, "am-admin").status_code == 200
    # implement is running, so this is refused by the workflow (not by role) or accepted
    assert _skip(client, plan, "deploy", "dev-agent-operator").status_code != 403


def test_a_signed_link_cannot_approve_a_design(world):  # noqa: F811
    """The link names nobody, so it carries no role."""
    client, reg, plan, _ = world
    page = client.get(f"/api/v1/dev-agent/sessions/{plan.id}/review?token={sign_action_token(plan.id, 'review')}")
    assert page.status_code == 200 and "decision=approve" not in page.text
    url = f"/api/v1/dev-agent/sessions/{plan.id}/action?decision=approve&token={sign_action_token(plan.id, 'approve')}"
    r = client.post(url)
    assert r.status_code == 403 and "approver" in r.text
    assert _untouched(reg, plan)
