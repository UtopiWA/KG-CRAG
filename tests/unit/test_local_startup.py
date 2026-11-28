"""本地启动准备只使用替身，不启动或停止真实容器。"""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from kg_crag.application import local_startup as module
from kg_crag.settings import Settings


def settings(**values: object) -> Settings:
    return Settings(_env_file=None, **{"enable_live_query": True, **values})


@pytest.mark.parametrize(
    "url",
    [
        "https://localhost:6333",
        "http://localhost:6335",
        "http://host:6333",
        "http://localhost:6333/proxy",
        "http://user:PRIVATE@localhost:6333",
        "http://localhost:6333?q=1",
    ],
)
def test_custom_service_never_manages_containers(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(*args: object) -> bool:
        raise AssertionError("must not probe custom service")

    monkeypatch.setattr(module, "_ready", unexpected)
    module.prepare_local_qdrant(settings(qdrant_url=url), Path.cwd())


def test_offline_and_explicit_skip_do_not_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "_ready", lambda _: pytest.fail("unexpected probe"))
    module.prepare_local_qdrant(settings(enable_live_query=False), Path.cwd())
    module.prepare_local_qdrant(settings(), Path.cwd(), auto_start=False)


def test_existing_ready_service_does_not_require_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "_ready", lambda _: True)
    monkeypatch.setattr(
        module.shutil, "which", lambda _: pytest.fail("must reuse existing service")
    )
    module.prepare_local_qdrant(settings(), Path.cwd())


def test_starts_only_qdrant_and_waits_for_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    ready = iter([False, False, True])
    calls: list[list[str]] = []
    monkeypatch.setattr(module, "_ready", lambda _: next(ready))
    monkeypatch.setattr(module.shutil, "which", lambda _: "docker")
    monkeypatch.setattr(module.time, "sleep", lambda _: None)

    def run(command: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append(command)
        assert kwargs["capture_output"] and kwargs["timeout"]
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(module.subprocess, "run", run)
    module.prepare_local_qdrant(settings(), Path.cwd())
    assert calls == [
        ["docker", "info", "--format", "{{.ServerVersion}}"],
        ["docker", "compose", "--profile", "stores", "up", "-d", "--no-deps", "qdrant"],
    ]


@pytest.mark.parametrize("mode", ["missing", "daemon", "compose", "timeout"])
def test_startup_failures_are_bounded_and_sanitized(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "_ready", lambda _: False)
    monkeypatch.setattr(module.shutil, "which", lambda _: None if mode == "missing" else "docker")

    def run(command: list[str], **kwargs: object) -> SimpleNamespace:
        if mode == "timeout":
            raise subprocess.TimeoutExpired(command, 1, output=b"PRIVATE")
        return SimpleNamespace(
            returncode=1 if mode == "daemon" or "compose" in command else 0, stderr=b"PRIVATE"
        )

    monkeypatch.setattr(module.subprocess, "run", run)
    with pytest.raises(RuntimeError) as captured:
        module.prepare_local_qdrant(settings(), Path.cwd())
    assert "PRIVATE" not in str(captured.value)


def test_readiness_timeout_and_invalid_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "_ready", lambda _: False)
    monkeypatch.setattr(module, "_docker", lambda *args: None)
    monkeypatch.setattr(module.shutil, "which", lambda _: "docker")
    ticks = iter([0, 0, 2])
    monkeypatch.setattr(module.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    with pytest.raises(RuntimeError, match="Qdrant"):
        module.prepare_local_qdrant(settings(), Path.cwd(), wait_seconds=1)
    with pytest.raises(ValueError):
        module.prepare_local_qdrant(settings(), Path.cwd(), wait_seconds=181)


def test_probe_uses_readiness_endpoint_without_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []

    class Connection:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def request(self, method: str, path: str, *, headers: dict[str, str]) -> None:
            seen.extend([method, path, headers])

        def getresponse(self) -> SimpleNamespace:
            return SimpleNamespace(status=302)

        def close(self) -> None:
            seen.append("closed")

    monkeypatch.setattr(module.http.client, "HTTPConnection", Connection)
    assert not module._ready(settings(qdrant_api_key="PRIVATE"))
    assert seen == ["GET", "/readyz", {"api-key": "PRIVATE"}, "closed"]
