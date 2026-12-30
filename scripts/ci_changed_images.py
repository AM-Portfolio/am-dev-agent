"""Say which images a change touches, from a list of changed file paths.

Reads one path per line on stdin and prints `api=true|false`, `worker=...`, `gateway=...`
(the format GitHub Actions expects in $GITHUB_OUTPUT). Used by .github/workflows/am-dev-agent.yml
so a YAML edit under deploy/ does not rebuild and republish the API image.
"""

from __future__ import annotations

import sys

SHARED = ("src/", "pyproject.toml")
IMAGES: dict[str, tuple[str, ...]] = {
    "api": (*SHARED, "Dockerfile", "helm/"),
    "worker": (*SHARED, "migrations/", "Dockerfile.worker", "deploy/worker/"),
    "gateway": (*SHARED, "deploy/llm-gateway.Dockerfile"),
}


def changed_images(paths: list[str]) -> dict[str, bool]:
    clean = [p.strip().replace("\\", "/") for p in paths if p.strip()]
    # A trigger ending in "/" is a folder (prefix match); anything else is one exact file.
    def hit(path: str, trigger: str) -> bool:
        return path.startswith(trigger) if trigger.endswith("/") else path == trigger

    return {name: any(hit(p, t) for p in clean for t in triggers) for name, triggers in IMAGES.items()}


def main() -> None:
    result = changed_images(sys.stdin.read().splitlines())
    for name, hit in result.items():
        print(f"{name}={'true' if hit else 'false'}")


if __name__ == "__main__":
    main()
