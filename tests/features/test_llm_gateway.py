"""LLM gateway: CLI backends behind an OpenAI-shaped API, with fall-through on cap, login, timeout, bad JSON."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from am_dev_agent.app import create_app
from am_dev_agent.features.llm_gateway.jsonfix import extract_json_object
from am_dev_agent.features.llm_gateway.runner import RunResult
from am_dev_agent.features.llm_gateway.service import GatewayError, GatewayService
from am_dev_agent.features.llm_gateway.state import GatewayState

KEY = "test-gateway-key-0123456789abcdef-long-enough"
HEAD = {"Authorization": f"Bearer {KEY}"}
ASK = {"model": "cli-auto", "messages": [{"role": "user", "content": "hi"}]}


class Clock:
    def __init__(self, t: float = 1_800_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class FakeCli:
    """Scripted CLIs: one list of RunResults per backend, consumed in order (the last one repeats)."""

    def __init__(self, **scripts: list[RunResult]) -> None:
        self.scripts = scripts
        self.calls: list[tuple[str, list[str], dict]] = []

    def __call__(self, call, *, timeout, env, cwd) -> RunResult:
        backend = call.argv[0].removeprefix("bin-")
        self.calls.append((backend, call.argv, dict(env)))
        script = self.scripts.get(backend) or [RunResult(1, "", "boom")]
        n = sum(1 for c in self.calls if c[0] == backend)
        return script[min(n, len(script)) - 1]

    def count(self, backend: str) -> int:
        return sum(1 for c in self.calls if c[0] == backend)


def ok(text: str) -> RunResult:
    return RunResult(0, text)


CAP = RunResult(1, "", "Error: usage limit reached, resets at 5pm")
LOGIN = RunResult(1, "", "Not logged in. Please log in with /login")
TIMEOUT = RunResult(-9, "", "", timed_out=True)


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("DEV_AGENT_GATEWAY_KEY", KEY)
    monkeypatch.setenv("DEV_AGENT_GATEWAY_BACKENDS", "cursor,antigravity")
    monkeypatch.setenv("DEV_AGENT_GATEWAY_QUEUE_SEC", "0")
    for b in ("cursor", "antigravity", "claude"):
        monkeypatch.setenv(f"DEV_AGENT_GATEWAY_{b.upper()}_BIN", f"bin-{b}")
    monkeypatch.delenv("DEV_AGENT_GATEWAY_STATE_FILE", raising=False)


def client(cli: FakeCli, clock: Clock | None = None) -> tuple[TestClient, GatewayService]:
    app = create_app()
    svc = GatewayService(runner=cli, clock=clock or Clock())
    app.state.llm_gateway = svc
    return TestClient(app), svc


def post(c: TestClient, body=None):
    return c.post("/v1/llm/chat/completions", json=body or ASK, headers=HEAD)


def test_first_backend_answers_in_openai_shape():
    c, _ = client(FakeCli(cursor=[ok("hello")]))
    r = post(c)
    assert r.status_code == 200
    body = r.json()
    assert body["choices"][0]["message"]["content"] == "hello"
    assert body["x_gateway"]["backend"] == "cursor" and body["x_gateway"]["skipped"] == {}


def test_cap_falls_to_next_backend_and_cools_down_the_capped_one():
    cli = FakeCli(cursor=[CAP], antigravity=[ok("from agy")])
    c, _ = client(cli)
    first = post(c).json()
    assert first["x_gateway"]["backend"] == "antigravity"
    assert first["x_gateway"]["skipped"]["cursor"].startswith("cap")
    post(c)
    assert cli.count("cursor") == 1  # second request skipped it during cool-down


def test_cooldown_ends_and_backend_is_used_again():
    clock = Clock()
    cli = FakeCli(cursor=[CAP, ok("back")], antigravity=[ok("agy")])
    c, _ = client(cli, clock)
    assert post(c).json()["x_gateway"]["backend"] == "antigravity"
    clock.t += 1801
    assert post(c).json()["x_gateway"]["backend"] == "cursor"


def test_login_needed_skips_backend_and_all_logged_out_is_503():
    c, _ = client(FakeCli(cursor=[LOGIN], antigravity=[ok("agy")]))
    assert post(c).json()["x_gateway"]["backend"] == "antigravity"
    c2, _ = client(FakeCli(cursor=[LOGIN], antigravity=[LOGIN]))
    r = post(c2)
    assert r.status_code == 503 and "login needed" in r.json()["error"]["message"]


def test_every_backend_capped_is_429_with_retry_after():
    c, _ = client(FakeCli(cursor=[CAP], antigravity=[CAP]))
    r = post(c)
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) > 0


def test_timeout_moves_on_to_next_backend():
    c, _ = client(FakeCli(cursor=[TIMEOUT], antigravity=[ok("agy")]))
    body = post(c).json()
    assert body["x_gateway"]["backend"] == "antigravity"
    assert body["x_gateway"]["skipped"]["cursor"].startswith("timeout")


def test_exit_zero_limit_notice_counts_as_cap_not_as_an_answer():
    c, _ = client(FakeCli(cursor=[ok("You've reached your usage limit. Resets at 5pm")], antigravity=[ok("real")]))
    assert post(c).json()["choices"][0]["message"]["content"] == "real"


def test_long_answer_that_talks_about_limits_is_still_an_answer():
    text = "Rate limit handling matters. " * 30
    c, _ = client(FakeCli(cursor=[ok(text)]))
    assert post(c).json()["choices"][0]["message"]["content"] == text.strip()


JSON_ASK = {**ASK, "response_format": {"type": "json_object"}}


def test_json_wrapped_in_prose_is_extracted():
    c, _ = client(FakeCli(cursor=[ok('Sure!\n```json\n{"a": 1}\n```\nDone.')]))
    assert post(c, JSON_ASK).json()["choices"][0]["message"]["content"] == '{"a": 1}'


def test_bad_json_is_retried_once_then_next_backend_is_tried():
    cli = FakeCli(cursor=[ok("not json"), ok("still not")], antigravity=[ok('{"ok": true}')])
    c, _ = client(cli)
    body = post(c, JSON_ASK).json()
    assert cli.count("cursor") == 2  # one retry asking for JSON only
    assert body["x_gateway"]["backend"] == "antigravity"
    c2, _ = client(FakeCli(cursor=[ok("x")], antigravity=[ok("y")]))
    assert post(c2, JSON_ASK).status_code == 502


def test_daily_cap_stops_calls_and_next_day_resets():
    clock = Clock()
    cli = FakeCli(cursor=[ok("a")], antigravity=[ok("b")])
    import os
    os.environ["DEV_AGENT_GATEWAY_CAP_DEFAULT"] = "1"
    try:
        c, _ = client(cli, clock)
        assert post(c).json()["x_gateway"]["backend"] == "cursor"
        assert post(c).json()["x_gateway"]["backend"] == "antigravity"
        assert post(c).status_code == 429
        clock.t += 86400
        assert post(c).status_code == 200
    finally:
        del os.environ["DEV_AGENT_GATEWAY_CAP_DEFAULT"]


def test_claude_is_off_by_default_and_works_when_enabled(monkeypatch):
    c, _ = client(FakeCli(claude=[ok("c")]))
    r = post(c, {**ASK, "model": "cli-claude"})
    assert r.status_code == 400 and "disabled" in r.json()["error"]["message"]
    assert "cli-claude" not in [m["id"] for m in c.get("/v1/llm/models", headers=HEAD).json()["data"]]
    monkeypatch.setenv("DEV_AGENT_GATEWAY_BACKENDS", "claude")
    c2, _ = client(FakeCli(claude=[ok("c")]))
    assert post(c2, {**ASK, "model": "cli-claude"}).json()["x_gateway"]["backend"] == "claude"


def test_auth_fails_closed():
    c, _ = client(FakeCli(cursor=[ok("x")]))
    assert c.post("/v1/llm/chat/completions", json=ASK).status_code == 401
    assert c.post("/v1/llm/chat/completions", json=ASK, headers={"Authorization": "Bearer nope"}).status_code == 401


def test_no_key_configured_means_no_access(monkeypatch):
    monkeypatch.delenv("DEV_AGENT_GATEWAY_KEY")
    c, _ = client(FakeCli(cursor=[ok("x")]))
    assert post(c).status_code == 503


def test_busy_backend_is_skipped_when_queue_is_full():
    cli = FakeCli(cursor=[ok("a")], antigravity=[ok("b")])
    c, svc = client(cli)
    assert svc._slot("cursor").acquire(timeout=0)  # something else holds the only slot
    assert post(c).json()["x_gateway"]["backend"] == "antigravity"


def test_oversized_prompt_and_images_are_rejected():
    c, _ = client(FakeCli(cursor=[ok("x")]))
    big = {**ASK, "messages": [{"role": "user", "content": "x" * 100_001}]}
    assert post(c, big).status_code == 413
    img = {**ASK, "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "u"}}]}]}
    assert post(c, img).status_code == 400
    assert post(c, {**ASK, "model": "gpt-5"}).status_code == 404
    assert post(c, {**ASK, "stream": True}).status_code == 400


def test_gateway_key_is_not_passed_to_the_cli_process():
    cli = FakeCli(cursor=[ok("x")])
    c, _ = client(cli)
    post(c)
    assert "DEV_AGENT_GATEWAY_KEY" not in cli.calls[0][2]


def test_counts_survive_a_restart_via_state_file(tmp_path):
    path = tmp_path / "state.json"
    clock = Clock()
    s1 = GatewayState(clock=clock, path=path)
    s1.count_call("cursor")
    s1.cool("cursor", "cap")
    s2 = GatewayState(clock=clock, path=path)
    usable, why, _ = s2.available("cursor")
    assert not usable and "cap" in why
    assert s2.snapshot(("cursor",))["cursor"]["calls_today"] == 1


def test_health_and_metrics_report_fallbacks():
    cli = FakeCli(cursor=[CAP], antigravity=[ok("b")])
    c, _ = client(cli)
    post(c)
    health = c.get("/v1/llm/health", headers=HEAD).json()
    assert health["backends"]["cursor"]["cooldown_reason"] == "cap"
    metrics = c.get("/v1/llm/metrics", headers=HEAD).text
    assert 'backend="antigravity",event="served_after_fallback"' in metrics


@pytest.mark.parametrize(
    "text,expected",
    [('{"a": 1}', '{"a": 1}'), ('x {"a": {"b": 2}} y', '{"a": {"b": 2}}'), ("[1, 2]", None), ("no json", None)],
)
def test_extract_json_object(text, expected):
    assert extract_json_object(text) == expected


def test_gateway_error_carries_status():
    assert GatewayError(429, "x", 3).retry_after == 3


def test_standalone_app_serves_healthz_and_the_gateway_only():
    from am_dev_agent.features.llm_gateway.standalone import app

    c = TestClient(app)
    assert c.get("/healthz").json() == {"status": "ok"}
    assert c.get("/v1/llm/models", headers=HEAD).status_code == 200
    assert c.get("/api/v1/dev-agent/health").status_code == 404  # none of the session API is mounted


def test_probe_reports_ok_login_and_missing_binary_per_cli(monkeypatch):
    cli = FakeCli(cursor=[ok("OK")], antigravity=[LOGIN], claude=[CAP])
    svc = GatewayService(runner=cli, clock=Clock())
    assert svc.probe("cursor") == ("ok", "")
    assert svc.probe("antigravity")[0] == "login"
    assert svc.probe("claude")[0] == "cap"
    monkeypatch.setattr("am_dev_agent.features.llm_gateway.settings.binary_for", lambda b: None)
    assert svc.probe("cursor")[0] == "no-binary"


def test_selftest_runs_only_when_asked_and_never_logs_the_answer(monkeypatch, caplog):
    from am_dev_agent.features.llm_gateway import standalone

    cli = FakeCli(cursor=[ok("SECRET-ANSWER")], antigravity=[LOGIN])
    svc = GatewayService(runner=cli, clock=Clock())
    with caplog.at_level("INFO", logger="llm_gateway"):
        results = standalone.run_selftest(svc)
    assert results == {"cursor": "ok", "antigravity": "login"}
    assert "SECRET-ANSWER" not in caplog.text

    # start-up: off by default, one call per CLI when DEV_AGENT_GATEWAY_SELFTEST=1
    monkeypatch.setattr(standalone, "GatewayService", lambda: GatewayService(runner=FakeCli(cursor=[ok("x")]), clock=Clock()))
    with TestClient(standalone.app):
        pass
    monkeypatch.setenv("DEV_AGENT_GATEWAY_SELFTEST", "1")
    seen = []
    monkeypatch.setattr(standalone, "run_selftest", lambda s: seen.append(s))
    with TestClient(standalone.app):
        pass
    assert len(seen) == 1


def test_cursor_call_trusts_the_empty_work_folder_but_has_no_permission_bypass_flags():
    from am_dev_agent.features.llm_gateway.commands import build_call

    argv = build_call("cursor", "cursor-agent", "hi").argv
    assert "--trust" in argv
    assert not {"--yolo", "-f", "--force", "--dangerously-skip-permissions"} & set(argv)


def test_selftest_chat_question_goes_through_complete_and_failure_does_not_crash(monkeypatch, caplog):
    from am_dev_agent.features.llm_gateway import standalone

    monkeypatch.setenv("DEV_AGENT_GATEWAY_SELFTEST_PROMPT", "What is a mutual fund?")
    svc = GatewayService(runner=FakeCli(cursor=[ok("OK"), ok("A pooled investment.")]), clock=Clock())
    with caplog.at_level("INFO", logger="llm_gateway"):
        results = standalone.run_selftest(svc)
    assert results["chat"] == "ok" and "A pooled investment." in caplog.text

    broken = GatewayService(runner=FakeCli(cursor=[CAP], antigravity=[CAP]), clock=Clock())
    assert standalone.run_selftest(broken)["chat"] == "failed"


def test_short_guessable_key_is_refused_for_everyone_even_when_sent_correctly(monkeypatch):
    monkeypatch.setenv("DEV_AGENT_GATEWAY_KEY", "am-dev-agent-worker-secrets")  # a k8s Secret name, 27 chars
    c, _ = client(FakeCli(cursor=[ok("hi")]))
    r = c.post("/v1/llm/chat/completions", json=ASK, headers={"Authorization": "Bearer am-dev-agent-worker-secrets"})
    assert r.status_code == 503 and "too weak" in r.json()["detail"]
