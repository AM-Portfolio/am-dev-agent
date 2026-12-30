from am_dev_agent.shared.auth import _jwks_client


def test_key_requests_name_themselves():
    # auth.asrax.in answers Python's default User-Agent with 403
    client = _jwks_client("https://issuer.test/certs")
    assert client.headers.get("User-Agent") == "am-dev-agent"
