#!/usr/bin/python3
"""Send Hackatime/WakaTime heartbeats for FreeMilk agent activity.

FreeMilk does not fire editor hooks, so this watcher polls the per-chat state
files in ~/Library/Application Support/FreeMilk/PCChats and sends "ai coding"
heartbeats for the files the agent reads or edits in active chats. It does not
replay old sessions.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
WAKATIME_DIR = Path(os.environ.get("FREEMILK_WAKATIME_HOME") or (HOME / ".wakatime"))
CHATS_DIR = HOME / "Library" / "Application Support" / "FreeMilk" / "PCChats"
CLI = HOME / ".wakatime" / "wakatime-cli"
LOG = WAKATIME_DIR / "freemilk-wakatime.log"
STATE = WAKATIME_DIR / "freemilk-wakatime-state.json"
LOCK = WAKATIME_DIR / "freemilk-wakatime.lock"
PLUGIN = "FreeMilk/1.0 freemilk-wakatime/1.0.0"
ACTIVE_SECONDS = 300
RATE_LIMIT_SECONDS = 30
MAX_SEEN = 400

WRITE_TOOLS = {"create_file", "modify_file", "download_file", "delete_file"}
READ_TOOLS = {"read_file"}
SKIP_PREFIXES = ("/Applications/", "/System/", "/usr/", "/opt/", "/Library/", "/private/var/")
SKIP_FRAGMENTS = (
    "/node_modules/",
    "/.git/",
    "/.venv/",
    "/vendor/",
    "/deriveddata/",
)

PROJECT_RE = re.compile(r"project folder, the root, is (.+?)\. Relative paths")
SCRATCHPAD_RE = re.compile(r"scratchpad, (.+?):")


def log(message: str) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        with LOG.open("a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {message}\n")
    except Exception:
        pass


def load_state() -> dict:
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
        if isinstance(state, dict):
            state.setdefault("chats", {})
            state.setdefault("sent", {})
            return state
    except Exception:
        pass
    return {"chats": {}, "sent": {}}


def save_state(state: dict) -> None:
    try:
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(STATE)
    except Exception as exc:
        log(f"state save failed: {exc}")


def chat_context(msgs: list, conversation_history: list | None = None) -> tuple:
    root = ""
    scratch = ""

    def scan(texts: list) -> None:
        nonlocal root, scratch
        for text in texts:
            if not isinstance(text, str):
                continue
            if not root:
                match = PROJECT_RE.search(text)
                if match:
                    root = match.group(1).strip()
            if not scratch:
                match = SCRATCHPAD_RE.search(text)
                if match:
                    scratch = match.group(1).strip()

    def scan_messages(messages: list) -> None:
        for message in messages:
            content = message.get("content")
            if isinstance(content, str):
                scan([content])
            elif isinstance(content, list):
                scan(
                    [
                        block.get("text", "")
                        for block in content
                        if isinstance(block, dict) and block.get("type") == "text"
                    ]
                )
            if root and scratch:
                return

    scan_messages(msgs[:2])
    if (not root or not scratch) and isinstance(conversation_history, list):
        for message in reversed(conversation_history):
            if not isinstance(message, dict):
                continue
            provider_context = message.get("providerContext")
            encoded = (
                provider_context.get("transcriptData")
                if isinstance(provider_context, dict)
                else None
            )
            if not isinstance(encoded, str):
                continue
            try:
                transcript = json.loads(base64.b64decode(encoded))
            except Exception:
                continue
            if not isinstance(transcript, list):
                continue
            for transcript_message in transcript[:2]:
                if not isinstance(transcript_message, dict):
                    continue
                content = transcript_message.get("content")
                if isinstance(content, str):
                    scan([content])
                elif isinstance(content, list):
                    scan(
                        [
                            block.get("text", "")
                            for block in content
                            if isinstance(block, dict) and block.get("type") == "text"
                        ]
                    )
            if root and scratch:
                break
    if not root or not scratch:
        scan_messages(msgs[2:])
    return root, scratch


def tool_calls(msgs: list) -> list:
    calls = []
    for message in msgs:
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            tool_id = block.get("id") or ""
            name = block.get("name") or ""
            payload = block.get("input")
            if not isinstance(payload, dict):
                payload = {}
            if not tool_id:
                digest = hashlib.sha1(
                    (name + json.dumps(payload, sort_keys=True)).encode("utf-8")
                ).hexdigest()
                tool_id = "h:" + digest
            calls.append((tool_id, name, payload))
    return calls


def tool_results(msgs: list) -> dict:
    results = {}
    for message in msgs:
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            tool_id = block.get("tool_use_id") or ""
            raw = block.get("content")
            if isinstance(raw, str):
                text = raw
            else:
                text = json.dumps(raw)
            results[tool_id] = text
    return results


def result_ok(text) -> bool:
    if not isinstance(text, str):
        return False
    stripped = text.lstrip()
    if not stripped:
        return False
    return not stripped.upper().startswith("ERROR")


def resolve_path(value, base: str) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    path = os.path.expanduser(value.strip())
    if not os.path.isabs(path):
        if not base:
            return ""
        path = os.path.join(base, path)
    return os.path.normpath(path)


def skipped(path: str) -> bool:
    lower = path.lower()
    if lower.startswith(tuple(prefix.lower() for prefix in SKIP_PREFIXES)):
        return True
    return any(fragment in lower for fragment in SKIP_FRAGMENTS)


def file_candidates(calls: list, base: str) -> list:
    candidates = []
    for tool_id, name, payload in calls:
        if name in WRITE_TOOLS:
            path = resolve_path(payload.get("file_path"), base)
            if path and os.path.isfile(path) and not skipped(path):
                candidates.append((tool_id, path, True))
        elif name == "move_file":
            path = resolve_path(payload.get("destination_path"), base)
            if path and os.path.isfile(path) and not skipped(path):
                candidates.append((tool_id, path, True))
        elif name in READ_TOOLS:
            path = resolve_path(payload.get("file_path"), base)
            if path and os.path.isfile(path) and not skipped(path):
                candidates.append((tool_id, path, False))
    return candidates


def pick_candidate(candidates: list):
    writes = [item for item in candidates if item[2]]
    if writes:
        return writes[-1]
    if candidates:
        return candidates[-1]
    return None


def send_heartbeat(entity: str, entity_type: str, write: bool, project_root: str) -> bool:
    if not CLI.exists():
        log("missing wakatime-cli")
        return False
    args = [
        str(CLI),
        "--entity",
        entity,
        "--plugin",
        PLUGIN,
        "--category",
        "ai coding",
        "--timeout",
        "10",
        "--sync-offline-activity",
        "5",
    ]
    if entity_type != "file":
        args.extend(["--entity-type", entity_type])
    if entity_type == "file" and write:
        args.append("--write")
    if project_root and os.path.isdir(project_root):
        args.extend(
            [
                "--project-folder",
                project_root,
                "--alternate-project",
                os.path.basename(project_root.rstrip("/")),
            ]
        )
    elif entity_type == "file":
        args.extend(["--alternate-project", "FreeMilk"])
    try:
        result = subprocess.run(
            args,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=25,
        )
    except Exception as exc:
        log(f"heartbeat failed: {exc}")
        return False
    if result.returncode != 0:
        log(f"heartbeat exit {result.returncode}: {result.stderr.strip()[:300]}")
        return False
    return True


def update_seen(chat_state: dict, new_calls: list) -> None:
    seen = list(chat_state.get("seen", []))
    known = set(seen)
    for tool_id, _, _ in new_calls:
        if tool_id not in known:
            seen.append(tool_id)
            known.add(tool_id)
    chat_state["seen"] = seen[-MAX_SEEN:]
    chat_state["updated"] = time.time()
    chat_state["seeded"] = True


def process_chat(chat_dir: Path, state: dict, now: float) -> int:
    chat_id = chat_dir.name
    resumable = chat_dir / "resumable.json"
    if not resumable.exists():
        return 0
    try:
        mtime = resumable.stat().st_mtime
    except OSError:
        return 0
    try:
        data = json.loads(resumable.read_text(encoding="utf-8"))
        encoded = data.get("checkpoint", {}).get("messagesData")
        if not encoded:
            return 0
        msgs = json.loads(base64.b64decode(encoded))
        if not isinstance(msgs, list):
            return 0
    except Exception:
        return 0

    chat_state = state["chats"].get(chat_id)
    new_chat = chat_state is None
    if new_chat:
        chat_state = {"seen": [], "seeded": False}
        state["chats"][chat_id] = chat_state

    known = set(chat_state.get("seen", []))
    results = tool_results(msgs)
    calls = [item for item in tool_calls(msgs) if item[0] in results]
    new_calls = [item for item in calls if item[0] not in known]
    if new_chat:
        # Seed what already completed before the watcher first saw this chat.
        update_seen(chat_state, calls)
        return 0
    if not new_calls:
        return 0
    ok_calls = [item for item in new_calls if result_ok(results.get(item[0]))]
    if not ok_calls:
        update_seen(chat_state, new_calls)
        return 0

    if now - mtime > ACTIVE_SECONDS:
        update_seen(chat_state, new_calls)
        return 0

    root, scratch = chat_context(msgs, data.get("conversationHistory"))
    base = root or scratch
    candidate = pick_candidate(file_candidates(ok_calls, base))

    if candidate:
        _, entity, write = candidate
        entity_type = "file"
    else:
        entity, write, entity_type = "FreeMilk", False, "app"

    sent = state["sent"]
    last = float(sent.get(entity, 0))
    if now - last < RATE_LIMIT_SECONDS:
        update_seen(chat_state, new_calls)
        return 0
    if not send_heartbeat(entity, entity_type, write, root):
        return 0
    update_seen(chat_state, new_calls)
    sent[entity] = now
    log(f"accepted by wakatime-cli {entity} write={write} chat={chat_id} active_age={int(now - mtime)}s")
    return 1


def main() -> int:
    try:
        LOCK.parent.mkdir(parents=True, exist_ok=True)
        lock_handle = LOCK.open("w")
        try:
            fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0
    except Exception:
        lock_handle = None

    try:
        if not CHATS_DIR.is_dir():
            log(f"missing chats dir {CHATS_DIR}")
            return 0
        state = load_state()
        now = time.time()
        sent = 0
        for chat_dir in sorted(CHATS_DIR.iterdir()):
            if not chat_dir.is_dir():
                continue
            try:
                sent += process_chat(chat_dir, state, now)
            except Exception as exc:
                log(f"chat {chat_dir.name} failed: {exc}")
        live = {p.name for p in CHATS_DIR.iterdir() if p.is_dir()}
        for chat_id in list(state["chats"].keys()):
            if chat_id not in live:
                del state["chats"][chat_id]
        save_state(state)
        if sent:
            log(f"cycle accepted={sent}")
    except Exception as exc:
        log(f"cycle failed: {exc}")
    finally:
        if lock_handle is not None:
            lock_handle.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
