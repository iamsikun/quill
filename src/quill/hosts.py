"""Run one prompt in a fresh, tool-less host session and return its final text.

`quill reader run` and `quill align run` use this so that the CLI, not the writer,
chooses what the reader or comparer sees and records what came back. The session is
non-persistent, has no tools, MCP servers or slash commands, and receives only the
prompt on stdin. Authentication is the host CLI's own; no keys pass through Quill.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import shutil
import subprocess
import tempfile
from typing import Any

HOSTS = ("claude", "codex")


def host_command(host: str) -> list[str]:
    if host == "claude":
        return ["claude", "-p", "--no-session-persistence", "--output-format", "stream-json", "--verbose",
                "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                "--safe-mode", "--disable-slash-commands", "--tools", ""]
    if host == "codex":
        return ["codex", "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only", "--json", "-"]
    raise ValueError(f"unknown host {host!r}; choose one of {', '.join(HOSTS)}")


def final_text(stdout: str) -> str:
    """The last assistant message in a Claude stream-json or Codex --json transcript."""
    texts: list[str] = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "result" and isinstance(event.get("result"), str):
            return event["result"]
        item = event.get("item") or {}
        if event.get("type") == "item.completed" and item.get("type") == "agent_message":
            texts.append(item.get("text", ""))
        if event.get("type") == "assistant":
            texts += [p.get("text", "") for p in event.get("message", {}).get("content", [])
                      if isinstance(p, dict) and p.get("type") == "text"]
    return texts[-1].strip() if texts else ""


def extract_json_object(text: str) -> dict[str, Any]:
    """The first complete top-level JSON object in a model reply (fences and prose around it are ignored)."""
    decoder = json.JSONDecoder()
    for start, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("the host reply contains no JSON object")


@dataclass(frozen=True)
class HostRun:
    host: str
    host_version: str
    command: tuple[str, ...]
    exit_code: int
    stdout: str
    stderr: str
    text: str


def host_version(host: str) -> str:
    try:
        done = subprocess.run([host, "--version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    return (done.stdout or done.stderr).strip().splitlines()[0] if (done.stdout or done.stderr).strip() else "unknown"


def run_host(host: str, prompt: str, *, timeout: int = 600) -> HostRun:
    """Run the prompt once in a throwaway directory so no project files or instructions are visible."""
    argv = host_command(host)
    if shutil.which(argv[0]) is None:
        raise RuntimeError(f"`{argv[0]}` is not on PATH; install and sign in to the host CLI first")
    with tempfile.TemporaryDirectory(prefix="quill-reader-") as cwd:
        done = subprocess.run(argv, cwd=cwd, input=prompt, capture_output=True, text=True, timeout=timeout)
    return HostRun(host=host, host_version=host_version(argv[0]), command=tuple(argv), exit_code=done.returncode,
                   stdout=done.stdout, stderr=done.stderr, text=final_text(done.stdout))
