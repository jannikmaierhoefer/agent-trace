from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

DEFAULT_HOST = "https://cloud.langfuse.com"
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_MISSING_CONFIG = 2
EXIT_UNSUPPORTED = 3
EXIT_SETTINGS_ERROR = 4

SESSION_FILE = Path(".langfuse/current-session.json")
TRACES_DIR = Path(".langfuse/traces")
HOOKS_DIR = Path(".langfuse/hooks")
LOGS_DIR = Path(".langfuse/logs")
CONFIG_FILE = Path(".langfuse/config.json")
CLAUDE_SETTINGS = Path(".claude/settings.local.json")

STOP_HOOK_FILENAME = "write_session_state.py"
POST_TOOL_HOOK_FILENAME = "link_git_commit.py"
STOP_HOOK_COMMAND = f"./{(HOOKS_DIR / STOP_HOOK_FILENAME).as_posix()}"
POST_TOOL_HOOK_COMMAND = f"./{(HOOKS_DIR / POST_TOOL_HOOK_FILENAME).as_posix()}"


STOP_HOOK_SCRIPT = """#!/usr/bin/env python3
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


def now_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def git_repo_root() -> Path | None:
    try:
        out = subprocess.check_output(["git", "rev-parse", "--show-toplevel"], stderr=subprocess.DEVNULL)
        return Path(out.decode().strip())
    except Exception:
        return None


def log(repo_root: Path | None, message: str) -> None:
    if repo_root is None:
        return
    try:
        log_dir = repo_root / ".langfuse" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        with (log_dir / "langfuse-hook.log").open("a", encoding="utf-8") as f:
            f.write(f"{now_utc()} stop-hook: {message}\\n")
    except Exception:
        pass


def read_payload() -> dict:
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"payload": parsed}
    except Exception:
        return {"raw_payload": raw}


def deep_find(data, keys):
    if isinstance(data, dict):
        for key, value in data.items():
            if str(key).lower() in keys and isinstance(value, str) and value.strip():
                return value.strip()
            found = deep_find(value, keys)
            if found:
                return found
    if isinstance(data, list):
        for item in data:
            found = deep_find(item, keys)
            if found:
                return found
    return None


def atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, sort_keys=True)
        f.write("\\n")
    tmp_path.replace(path)


def main() -> int:
    repo_root = git_repo_root()
    if repo_root is None:
        return 0

    payload = read_payload()
    env = os.environ

    session_id = (
        env.get("CLAUDE_SESSION_ID")
        or env.get("LANGFUSE_SESSION_ID")
        or deep_find(payload, {"session_id", "sessionid"})
        or deep_find(payload, {"trace_id", "traceid"})
    )
    trace_id = env.get("LANGFUSE_TRACE_ID") or deep_find(payload, {"trace_id", "traceid"})
    trace_url = env.get("LANGFUSE_TRACE_URL") or deep_find(payload, {"trace_url", "traceurl"})

    if not session_id:
        log(repo_root, "No session id found in payload/environment.")
        return 0

    session_file = repo_root / ".langfuse" / "current-session.json"
    started_at = now_utc()
    if session_file.exists():
        try:
            existing = json.loads(session_file.read_text(encoding="utf-8"))
            started_at = existing.get("started_at", started_at)
        except Exception:
            pass

    state = {
        "session_id": session_id,
        "trace_id": trace_id,
        "trace_url": trace_url,
        "started_at": started_at,
        "last_updated_at": now_utc(),
    }
    atomic_write_json(session_file, state)
    log(repo_root, f"Session state written for session_id={session_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""


POST_TOOL_HOOK_SCRIPT = """#!/usr/bin/env python3
import base64
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path


def now_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def git_repo_root() -> Path | None:
    try:
        out = subprocess.check_output(["git", "rev-parse", "--show-toplevel"], stderr=subprocess.DEVNULL)
        return Path(out.decode().strip())
    except Exception:
        return None


def run_git(args, cwd: Path) -> str:
    return subprocess.check_output(["git", *args], cwd=str(cwd), stderr=subprocess.DEVNULL).decode().strip()


def log(repo_root: Path | None, message: str) -> None:
    if repo_root is None:
        return
    try:
        log_dir = repo_root / ".langfuse" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        with (log_dir / "langfuse-hook.log").open("a", encoding="utf-8") as f:
            f.write(f"{now_utc()} post-tool-hook: {message}\\n")
    except Exception:
        pass


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def read_payload() -> dict:
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"payload": parsed}
    except Exception:
        return {"raw_payload": raw}


def collect_command_candidates(data, out):
    if isinstance(data, dict):
        for key, value in data.items():
            k = str(key).lower()
            if k in {"command", "cmd"} and isinstance(value, str):
                out.append(value)
            elif k in {"argv", "arguments"} and isinstance(value, list):
                joined = " ".join(str(v) for v in value)
                out.append(joined)
            collect_command_candidates(value, out)
    elif isinstance(data, list):
        for item in data:
            collect_command_candidates(item, out)


def is_git_commit(command: str) -> bool:
    return bool(re.search(r"(^|\\s)git\\s+commit(\\s|$)", command))


def parse_github_commit_url(remote_url: str, sha: str) -> str | None:
    remote = remote_url.strip()
    if remote.endswith(".git"):
        remote = remote[:-4]

    ssh_match = re.match(r"^git@github\\.com:(?P<slug>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$", remote)
    if ssh_match:
        return f"https://github.com/{ssh_match.group('slug')}/commit/{sha}"

    https_match = re.match(
        r"^(https|ssh)://git@github\\.com/(?P<slug>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$",
        remote,
    )
    if https_match:
        return f"https://github.com/{https_match.group('slug')}/commit/{sha}"

    plain_https_match = re.match(r"^https://github\\.com/(?P<slug>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$", remote)
    if plain_https_match:
        return f"https://github.com/{plain_https_match.group('slug')}/commit/{sha}"
    return None


def atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, sort_keys=True)
        f.write("\\n")
    tmp_path.replace(path)


def send_langfuse_observation(config: dict, session_state: dict, metadata: dict, repo_root: Path) -> None:
    host = (config.get("host") or os.environ.get("LANGFUSE_HOST") or "https://cloud.langfuse.com").rstrip("/")
    public_key = config.get("public_key") or os.environ.get("LANGFUSE_PUBLIC_KEY")
    secret_key = config.get("secret_key") or os.environ.get("LANGFUSE_SECRET_KEY")
    if not public_key or not secret_key:
        log(repo_root, "Missing Langfuse credentials, skipping API call.")
        return

    trace_id = session_state.get("trace_id") or session_state.get("session_id")
    if not trace_id:
        log(repo_root, "Missing trace/session id, skipping API call.")
        return

    span_id = uuid.uuid4().hex[:16]
    payload = {
        "batch": [
            {
                "id": str(uuid.uuid4()),
                "timestamp": now_utc(),
                "type": "span-create",
                "body": {
                    "id": span_id,
                    "traceId": trace_id,
                    "name": "git-commit",
                    "input": {"event": "git commit"},
                    "metadata": metadata,
                },
            }
        ]
    }
    encoded_auth = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()
    req = urllib.request.Request(
        f"{host}/api/public/ingestion",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Basic {encoded_auth}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5):
            pass
        log(repo_root, f"Sent git-commit observation for trace_id={trace_id}")
    except urllib.error.URLError as exc:
        log(repo_root, f"Langfuse API call failed: {exc.__class__.__name__}")
    except Exception as exc:
        log(repo_root, f"Unexpected API error: {exc.__class__.__name__}")


def main() -> int:
    repo_root = git_repo_root()
    if repo_root is None:
        return 0

    payload = read_payload()
    candidates = []
    collect_command_candidates(payload, candidates)
    for env_key in ("CLAUDE_TOOL_INPUT", "TOOL_INPUT", "CLAUDE_LAST_COMMAND"):
        if os.environ.get(env_key):
            candidates.append(os.environ[env_key])

    if not any(is_git_commit(candidate) for candidate in candidates):
        return 0

    session_state_path = repo_root / ".langfuse" / "current-session.json"
    session_state = read_json(session_state_path)
    if not session_state:
        log(repo_root, "No current session state found. No-op.")
        return 0

    try:
        sha = run_git(["rev-parse", "HEAD"], repo_root)
        branch = run_git(["rev-parse", "--abbrev-ref", "HEAD"], repo_root)
        if branch == "HEAD":
            branch = "DETACHED"
        message = run_git(["log", "-1", "--pretty=%B"], repo_root)
        message_first_line = message.splitlines()[0] if message else ""
        remote = run_git(["remote", "get-url", "origin"], repo_root)
        commit_url = parse_github_commit_url(remote, sha)
    except Exception as exc:
        log(repo_root, f"Git metadata lookup failed: {exc.__class__.__name__}")
        return 0

    manifest = {
        "session_id": session_state.get("session_id"),
        "trace_url": session_state.get("trace_url"),
        "trace_id": session_state.get("trace_id"),
        "commit_sha": sha,
        "commit_url": commit_url,
        "branch": branch,
        "commit_message": message_first_line,
        "created_at": now_utc(),
    }

    metadata = {
        "commit_sha": sha,
        "commit_url": commit_url,
        "commit_message": message_first_line,
        "branch": branch,
    }

    config = read_json(repo_root / ".langfuse" / "config.json")
    send_langfuse_observation(config, session_state, metadata, repo_root)

    session_id = (session_state.get("session_id") or "unknown-session").strip()
    safe_session_id = re.sub(r"[^A-Za-z0-9._-]", "_", session_id)
    manifest_path = repo_root / ".langfuse" / "traces" / f"{safe_session_id}.json"
    try:
        atomic_write_json(manifest_path, manifest)
        log(repo_root, f"Trace manifest written: {manifest_path.name}")
    except Exception as exc:
        log(repo_root, f"Manifest write failed: {exc.__class__.__name__}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""


@dataclass
class StatusResult:
    in_git_repo: bool
    repo_root: Optional[Path]
    hooks_installed: bool
    hook_files_ok: bool
    langfuse_config_ok: bool
    enabled: bool
    session_timestamp: Optional[str]
    manifest_timestamp: Optional[str]
    manifest_trace_url: Optional[str]


def now_utc_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso_datetime(value: str) -> datetime:
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def git_repo_root(cwd: Path) -> Optional[Path]:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(cwd),
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except (FileNotFoundError, subprocess.CalledProcessError):
        return None
    return Path(out.strip())


def run_git(args: Iterable[str], cwd: Path) -> str:
    return subprocess.check_output(["git", *args], cwd=str(cwd), text=True).strip()


def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    ensure_dir(path.parent)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, sort_keys=True)
        f.write("\n")
    tmp.replace(path)


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON at {path}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object at {path}")
    return parsed


def save_json(path: Path, value: dict[str, Any]) -> None:
    ensure_dir(path.parent)
    with path.open("w", encoding="utf-8") as f:
        json.dump(value, f, indent=2, sort_keys=False)
        f.write("\n")


def parse_github_commit_url(remote_url: str, sha: str) -> Optional[str]:
    remote = remote_url.strip()
    if remote.endswith(".git"):
        remote = remote[:-4]

    ssh_match = re.match(r"^git@github\.com:(?P<slug>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$", remote)
    if ssh_match:
        return f"https://github.com/{ssh_match.group('slug')}/commit/{sha}"

    git_ssh_match = re.match(
        r"^(https|ssh)://git@github\.com/(?P<slug>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$",
        remote,
    )
    if git_ssh_match:
        return f"https://github.com/{git_ssh_match.group('slug')}/commit/{sha}"

    https_match = re.match(r"^https://github\.com/(?P<slug>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$", remote)
    if https_match:
        return f"https://github.com/{https_match.group('slug')}/commit/{sha}"
    return None


def ensure_hook_entry(settings: dict[str, Any], hook_name: str, matcher: str, command: str) -> bool:
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("Expected 'hooks' to be a JSON object in Claude settings.")

    entries = hooks.setdefault(hook_name, [])
    if not isinstance(entries, list):
        raise ValueError(f"Expected hooks.{hook_name} to be a list.")

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for hook in entry.get("hooks", []):
            if isinstance(hook, dict) and hook.get("command") == command:
                return False

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("matcher") == matcher and isinstance(entry.get("hooks"), list):
            entry["hooks"].append({"type": "command", "command": command})
            return True

    entries.append(
        {
            "matcher": matcher,
            "hooks": [{"type": "command", "command": command}],
        }
    )
    return True


def remove_hook_command(settings: dict[str, Any], hook_name: str, command: str) -> bool:
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return False
    entries = hooks.get(hook_name)
    if not isinstance(entries, list):
        return False

    changed = False
    kept_entries = []
    for entry in entries:
        if not isinstance(entry, dict):
            kept_entries.append(entry)
            continue
        original_hooks = entry.get("hooks", [])
        if not isinstance(original_hooks, list):
            kept_entries.append(entry)
            continue
        new_hooks = [
            hook
            for hook in original_hooks
            if not (isinstance(hook, dict) and hook.get("command") == command)
        ]
        if len(new_hooks) != len(original_hooks):
            changed = True
        if new_hooks:
            new_entry = dict(entry)
            new_entry["hooks"] = new_hooks
            kept_entries.append(new_entry)
    if changed:
        hooks[hook_name] = kept_entries
        if not hooks[hook_name]:
            del hooks[hook_name]
    return changed


def is_hook_configured(settings: dict[str, Any], hook_name: str, command: str) -> bool:
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return False
    entries = hooks.get(hook_name)
    if not isinstance(entries, list):
        return False
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for hook in entry.get("hooks", []):
            if isinstance(hook, dict) and hook.get("command") == command:
                return True
    return False


def write_hook_scripts(repo_root: Path, dry_run: bool) -> list[Path]:
    hooks_dir = repo_root / HOOKS_DIR
    stop_hook_path = hooks_dir / STOP_HOOK_FILENAME
    post_hook_path = hooks_dir / POST_TOOL_HOOK_FILENAME

    if dry_run:
        return [stop_hook_path, post_hook_path]

    ensure_dir(hooks_dir)
    stop_hook_path.write_text(STOP_HOOK_SCRIPT, encoding="utf-8")
    post_hook_path.write_text(POST_TOOL_HOOK_SCRIPT, encoding="utf-8")
    stop_hook_path.chmod(stop_hook_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    post_hook_path.chmod(post_hook_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return [stop_hook_path, post_hook_path]


def read_repo_config(repo_root: Path) -> dict[str, Any]:
    config_path = repo_root / CONFIG_FILE
    if not config_path.exists():
        return {}
    try:
        return load_json(config_path)
    except ValueError:
        return {}


def resolve_langfuse_config(
    repo_root: Path, args: argparse.Namespace, interactive: bool
) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    repo_config = read_repo_config(repo_root)
    env = os.environ

    host = args.host or repo_config.get("host") or env.get("LANGFUSE_HOST") or DEFAULT_HOST
    public_key = (
        getattr(args, "public_key", None)
        or repo_config.get("public_key")
        or env.get("LANGFUSE_PUBLIC_KEY")
    )
    secret_key = (
        getattr(args, "secret_key", None)
        or repo_config.get("secret_key")
        or env.get("LANGFUSE_SECRET_KEY")
    )
    project = args.project or repo_config.get("project") or env.get("LANGFUSE_PROJECT")

    if interactive:
        if not public_key:
            public_key = input("Langfuse public key (LANGFUSE_PUBLIC_KEY): ").strip()
        if not secret_key:
            secret_key = getpass.getpass("Langfuse secret key (LANGFUSE_SECRET_KEY): ").strip()

    if not public_key or not secret_key:
        return None, "Missing Langfuse credentials."

    return {
        "host": host,
        "public_key": public_key,
        "secret_key": secret_key,
        "project": project,
    }, None


def write_gitignore_entries(repo_root: Path, entries: list[str], dry_run: bool) -> bool:
    gitignore = repo_root / ".gitignore"
    existing: list[str] = []
    if gitignore.exists():
        existing = gitignore.read_text(encoding="utf-8").splitlines()
    append_entries = [entry for entry in entries if entry not in existing]
    if not append_entries:
        return False
    if dry_run:
        return True
    with gitignore.open("a", encoding="utf-8") as f:
        if existing and existing[-1].strip():
            f.write("\n")
        for entry in append_entries:
            f.write(f"{entry}\n")
    return True


def get_latest_manifest(repo_root: Path) -> Optional[dict[str, Any]]:
    traces_dir = repo_root / TRACES_DIR
    if not traces_dir.exists():
        return None
    manifests = sorted([p for p in traces_dir.glob("*.json") if p.is_file()], key=lambda p: p.stat().st_mtime, reverse=True)
    if not manifests:
        return None
    manifest_path = manifests[0]
    try:
        payload = load_json(manifest_path)
    except ValueError:
        return None
    payload["_path"] = str(manifest_path)
    payload["_mtime"] = datetime.fromtimestamp(manifest_path.stat().st_mtime, timezone.utc).isoformat()
    return payload


def format_utc_time(value: str) -> str:
    dt = parse_iso_datetime(value)
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def collect_status(repo_root: Path) -> StatusResult:
    settings_path = repo_root / CLAUDE_SETTINGS
    settings = {}
    if settings_path.exists():
        try:
            settings = load_json(settings_path)
        except ValueError:
            settings = {}

    stop_hook_path = repo_root / HOOKS_DIR / STOP_HOOK_FILENAME
    post_hook_path = repo_root / HOOKS_DIR / POST_TOOL_HOOK_FILENAME
    hook_files_ok = (
        stop_hook_path.exists()
        and post_hook_path.exists()
        and os.access(stop_hook_path, os.X_OK)
        and os.access(post_hook_path, os.X_OK)
    )
    hooks_installed = is_hook_configured(settings, "Stop", STOP_HOOK_COMMAND) and is_hook_configured(
        settings, "PostToolUse", POST_TOOL_HOOK_COMMAND
    )

    repo_config = read_repo_config(repo_root)
    langfuse_config_ok = bool(
        (repo_config.get("public_key") or os.environ.get("LANGFUSE_PUBLIC_KEY"))
        and (repo_config.get("secret_key") or os.environ.get("LANGFUSE_SECRET_KEY"))
    )

    session_timestamp: Optional[str] = None
    session_path = repo_root / SESSION_FILE
    if session_path.exists():
        try:
            session_data = load_json(session_path)
            stamp = session_data.get("last_updated_at")
            if isinstance(stamp, str):
                session_timestamp = format_utc_time(stamp)
        except ValueError:
            pass

    manifest = get_latest_manifest(repo_root)
    manifest_timestamp = None
    trace_url = None
    if manifest:
        created_at = manifest.get("created_at")
        if isinstance(created_at, str):
            manifest_timestamp = format_utc_time(created_at)
        else:
            manifest_timestamp = format_utc_time(manifest["_mtime"])
        if isinstance(manifest.get("trace_url"), str):
            trace_url = manifest.get("trace_url")

    enabled = hooks_installed and hook_files_ok and langfuse_config_ok
    return StatusResult(
        in_git_repo=True,
        repo_root=repo_root,
        hooks_installed=hooks_installed,
        hook_files_ok=hook_files_ok,
        langfuse_config_ok=langfuse_config_ok,
        enabled=enabled,
        session_timestamp=session_timestamp,
        manifest_timestamp=manifest_timestamp,
        manifest_trace_url=trace_url,
    )


def parse_since_filter(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    text = raw.strip()
    duration_match = re.match(r"^(?P<value>\d+)(?P<unit>[smhdw])$", text)
    if duration_match:
        value = int(duration_match.group("value"))
        unit = duration_match.group("unit")
        delta = {
            "s": timedelta(seconds=value),
            "m": timedelta(minutes=value),
            "h": timedelta(hours=value),
            "d": timedelta(days=value),
            "w": timedelta(weeks=value),
        }[unit]
        return datetime.now(timezone.utc) - delta
    return parse_iso_datetime(text)


def load_manifests(repo_root: Path) -> list[dict[str, Any]]:
    traces_dir = repo_root / TRACES_DIR
    if not traces_dir.exists():
        return []
    manifests: list[dict[str, Any]] = []
    for path in traces_dir.glob("*.json"):
        if not path.is_file():
            continue
        try:
            payload = load_json(path)
        except ValueError:
            continue
        created_at = payload.get("created_at")
        sort_ts: datetime
        if isinstance(created_at, str):
            try:
                sort_ts = parse_iso_datetime(created_at)
            except ValueError:
                sort_ts = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        else:
            sort_ts = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        payload["_path"] = str(path)
        payload["_sort_ts"] = sort_ts
        manifests.append(payload)
    manifests.sort(key=lambda m: m["_sort_ts"], reverse=True)
    return manifests


def open_url(url: str) -> None:
    if sys.platform == "darwin":
        subprocess.run(["open", url], check=False)
    else:
        subprocess.run(["xdg-open", url], check=False)


def enable_command(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    repo_root = git_repo_root(cwd)
    if repo_root is None:
        print("Not inside a git repository.")
        return EXIT_UNSUPPORTED

    non_interactive = bool(args.non_interactive or args.yes)
    config, error = resolve_langfuse_config(repo_root, args, interactive=not non_interactive)
    if error:
        print(
            "Missing configuration for non-interactive setup. "
            "Set LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY or run interactively."
        )
        return EXIT_MISSING_CONFIG if non_interactive else EXIT_ERROR

    assert config is not None
    settings_path = repo_root / CLAUDE_SETTINGS
    if settings_path.exists():
        try:
            settings = load_json(settings_path)
        except ValueError:
            print(f"Invalid JSON in {settings_path}. Please fix it and retry.")
            return EXIT_SETTINGS_ERROR
    else:
        settings = {}

    changed = False
    try:
        changed |= ensure_hook_entry(settings, "Stop", "*", STOP_HOOK_COMMAND)
        changed |= ensure_hook_entry(settings, "PostToolUse", "Bash", POST_TOOL_HOOK_COMMAND)
    except ValueError as exc:
        print(str(exc))
        return EXIT_SETTINGS_ERROR

    if args.dry_run:
        hook_paths = write_hook_scripts(repo_root, dry_run=True)
    else:
        hook_paths = write_hook_scripts(repo_root, dry_run=False)
        ensure_dir(repo_root / TRACES_DIR)
        ensure_dir(repo_root / LOGS_DIR)
        ensure_dir(repo_root / SESSION_FILE.parent)
        save_json(repo_root / CONFIG_FILE, config)
        if changed or not settings_path.exists():
            save_json(settings_path, settings)

    gitignore_changed = False
    if args.write_gitignore:
        gitignore_changed = write_gitignore_entries(
            repo_root,
            [".langfuse/current-session.json", ".langfuse/logs/", ".langfuse/config.json"],
            dry_run=args.dry_run,
        )

    print(f"Repo detected: {repo_root.name}")
    print(f"Installed hooks: {', '.join(str(p) for p in hook_paths)}")
    print(f"Wrote/updated: {settings_path}")
    print(f"Created: {repo_root / TRACES_DIR}")
    if gitignore_changed:
        print("Updated: .gitignore")
    if args.dry_run:
        print("Dry run complete. No files were changed.")
    else:
        print(
            "Next: start a Claude Code session, run git commit, then check "
            ".langfuse/traces/ or run 'langfuse traces'."
        )
    return EXIT_OK


def disable_command(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    repo_root = git_repo_root(cwd)
    if repo_root is None:
        print("Not inside a git repository.")
        return EXIT_UNSUPPORTED

    settings_path = repo_root / CLAUDE_SETTINGS
    changed = False
    if settings_path.exists():
        try:
            settings = load_json(settings_path)
        except ValueError:
            print(f"Invalid JSON in {settings_path}. Please fix it and retry.")
            return EXIT_SETTINGS_ERROR
        changed |= remove_hook_command(settings, "Stop", STOP_HOOK_COMMAND)
        changed |= remove_hook_command(settings, "PostToolUse", POST_TOOL_HOOK_COMMAND)
        if changed:
            save_json(settings_path, settings)

    if args.remove_files:
        hooks_dir = repo_root / HOOKS_DIR
        if hooks_dir.exists():
            shutil.rmtree(hooks_dir)
            changed = True

    if args.purge:
        traces_dir = repo_root / TRACES_DIR
        if traces_dir.exists():
            shutil.rmtree(traces_dir)
            changed = True

    if changed:
        print("Langfuse hooks disabled.")
    else:
        print("Langfuse hooks already disabled.")
    return EXIT_OK


def status_command(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    repo_root = git_repo_root(cwd)
    if repo_root is None:
        payload = {
            "enabled": False,
            "in_git_repo": False,
            "reason": "not in a git repository",
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print("Git repo: ⚠️ no")
            print("Enabled: no")
        return EXIT_OK

    status = collect_status(repo_root)
    payload = {
        "enabled": status.enabled,
        "in_git_repo": status.in_git_repo,
        "repo_root": str(status.repo_root),
        "hooks_installed": status.hooks_installed,
        "hook_files_ok": status.hook_files_ok,
        "langfuse_config_ok": status.langfuse_config_ok,
        "last_session_state": status.session_timestamp,
        "last_manifest": status.manifest_timestamp,
        "last_trace_url": status.manifest_trace_url,
    }

    if args.json:
        print(json.dumps(payload, indent=2))
        return EXIT_OK

    print(f"Enabled: {'yes' if status.enabled else 'no'}")
    print(f"Git repo: {'✅' if status.in_git_repo else '⚠️'}")
    print(f"Claude hooks installed: {'✅' if status.hooks_installed else '⚠️'}")
    print(f"Hook files present/executable: {'✅' if status.hook_files_ok else '⚠️'}")
    print(f"Langfuse config: {'✅' if status.langfuse_config_ok else '⚠️'}")
    if status.session_timestamp:
        print(f"Last session state: {status.session_timestamp}")
    else:
        print("Last session state: n/a")
    if status.manifest_timestamp:
        print(f"Last manifest: {status.manifest_timestamp}")
    else:
        print("Last manifest: n/a")
    if status.manifest_trace_url:
        print(f"Last trace link: {status.manifest_trace_url}")
    return EXIT_OK


def traces_command(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    repo_root = git_repo_root(cwd)
    if repo_root is None:
        print("Not inside a git repository.")
        return EXIT_UNSUPPORTED

    manifests = load_manifests(repo_root)
    since = parse_since_filter(args.since) if args.since else None
    if since is not None:
        manifests = [manifest for manifest in manifests if manifest.get("_sort_ts", datetime.min.replace(tzinfo=timezone.utc)) >= since]
    manifests = manifests[: args.limit]

    if args.open is not None:
        idx = args.open - 1
        if idx < 0 or idx >= len(manifests):
            print(f"Invalid index {args.open}.")
            return EXIT_ERROR
        url = manifests[idx].get("trace_url")
        if not isinstance(url, str):
            print("Selected trace has no URL.")
            return EXIT_ERROR
        open_url(url)
        return EXIT_OK

    if args.json:
        serializable = []
        for item in manifests:
            output = {k: v for k, v in item.items() if not k.startswith("_")}
            serializable.append(output)
        print(json.dumps(serializable, indent=2))
        return EXIT_OK

    if not manifests:
        print("No trace manifests found.")
        return EXIT_OK

    for idx, item in enumerate(manifests, start=1):
        created_at = item.get("created_at")
        if isinstance(created_at, str):
            display_time = format_utc_time(created_at)
        else:
            display_time = item.get("_sort_ts").replace(microsecond=0).isoformat().replace("+00:00", "Z")
        sha = str(item.get("commit_sha", ""))[:7]
        branch = item.get("branch", "")
        message = item.get("commit_message", "")
        trace_url = item.get("trace_url", "")
        commit_url = item.get("commit_url", "")
        session_id = item.get("session_id", "")
        print(
            f"[{idx}] {display_time} session={session_id} sha={sha} branch={branch} "
            f'msg="{message}" trace={trace_url} commit={commit_url}'
        )
    return EXIT_OK
