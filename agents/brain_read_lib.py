"""Shared brain-read gate helpers for Cursor hooks."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from typing import Any

import nova_settings

STATE_DIR = str(nova_settings.data_dir() / "brain-gate")
PENDING_HOT_FILE = os.path.join(STATE_DIR, "session_pending_hot.json")
ALIASES_FILE = os.path.join(STATE_DIR, "aliases.json")
DEBUG_LOG = os.path.join(STATE_DIR, "debug.log")

# advisory = remind only, never deny (default — avoids fighting after brain reads)
# enforce = block codebase tools until bootstrap complete
DEFAULT_GATE_MODE = "advisory"

VAULT_MCP_MARKERS = (
    "vault_read",
    "vault_write",
    "vault_patch",
    "vault_append",
    "vault_delete",
    "vault_list",
    "vault_move",
    "search_simple",
    "search_query",
)

REPO_DETECT_PATTERNS = (
    r"(?i)\b(?:repos?/|/workspace/git/)([A-Za-z0-9_.-]+)",
    r"(?i)@([A-Za-z0-9_.-]+)",
)


def repo_patterns() -> tuple[str, ...]:
    """The built-in patterns, plus the owner's own repo names ([hooks] repo_names in nova.toml)."""
    names = [re.escape(n) for n in nova_settings.repo_names() if n]
    named = (r"(?i)\b(" + "|".join(names) + r")\b",) if names else ()
    return REPO_DETECT_PATTERNS[:1] + named + REPO_DETECT_PATTERNS[1:]


def gate_mode() -> str:
    mode = nova_settings.setting("BRAIN_GATE_MODE", DEFAULT_GATE_MODE).strip().lower()
    return mode if mode in ("advisory", "enforce") else DEFAULT_GATE_MODE


def vault_root() -> str:
    root = nova_settings.vault_dir() or nova_settings.brain_dir() or nova_settings.data_dir() / "no-vault"
    return os.path.realpath(str(root))


def normalize_repo_slug(slug: str) -> str:
    return slug.lower().replace("_", "-")


def detect_repo_from_prompt(prompt: str) -> str:
    for pat in repo_patterns():
        m = re.search(pat, prompt)
        if m:
            return normalize_repo_slug(m.group(1))
    return ""


def default_state() -> dict[str, Any]:
    return {
        "hot": False,
        "search": False,
        "repo_profile": True,
        "required_repo": "",
        "last_generation_id": "",
    }


def parse_hook_payload(raw: str) -> tuple[dict[str, Any], str, dict[str, Any]]:
    data = json.loads(raw)
    tool_name = str(data.get("tool_name") or "")
    tool_input = data.get("tool_input")
    if tool_input is None:
        tool_input = {}
    elif isinstance(tool_input, str):
        try:
            tool_input = json.loads(tool_input)
        except json.JSONDecodeError:
            tool_input = {"_raw": tool_input}
    elif not isinstance(tool_input, dict):
        tool_input = {"_raw": str(tool_input)}
    return data, tool_name, tool_input


def _stable_key(data: dict[str, Any]) -> str:
    """Long-lived key: conversation_id, else session-scoped fallback."""
    conversation_id = str(data.get("conversation_id") or "")
    if conversation_id:
        return conversation_id
    session_id = str(data.get("session_id") or "")
    if session_id:
        return f"session:{session_id}"
    return ""


def _load_aliases() -> dict[str, str]:
    if not os.path.isfile(ALIASES_FILE):
        return {}
    try:
        with open(ALIASES_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _save_aliases(aliases: dict[str, str]) -> None:
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(ALIASES_FILE, "w", encoding="utf-8") as fh:
        json.dump(aliases, fh)


def _record_aliases(data: dict[str, Any], stable: str) -> None:
    """Remember generation_id/session_id → stable key for follow-up tool payloads."""
    if not stable:
        return
    aliases = _load_aliases()
    changed = False
    generation_id = str(data.get("generation_id") or "")
    session_id = str(data.get("session_id") or "")
    conversation_id = str(data.get("conversation_id") or "")

    if generation_id and generation_id != stable:
        if aliases.get(f"gen:{generation_id}") != stable:
            aliases[f"gen:{generation_id}"] = stable
            changed = True
    if session_id:
        session_key = f"session:{session_id}"
        target = conversation_id or stable
        if session_key != target and aliases.get(session_key) != target:
            aliases[session_key] = target
            changed = True
    if changed:
        _save_aliases(aliases)


def _resolve_alias(ephemeral: str) -> str:
    if not ephemeral:
        return ""
    aliases = _load_aliases()
    return aliases.get(f"gen:{ephemeral}") or aliases.get(ephemeral) or ""


def conversation_key(data: dict[str, Any]) -> str:
    """Resolve gate state key, migrating from generation_id when conversation_id appears."""
    stable = _stable_key(data)
    generation_id = str(data.get("generation_id") or "")

    if stable:
        _record_aliases(data, stable)
        if generation_id:
            _migrate_generation_state(stable, generation_id)
        return stable

    if generation_id:
        aliased = _resolve_alias(generation_id)
        if aliased:
            _migrate_generation_state(aliased, generation_id)
            return aliased
        return generation_id

    return ""


def _migrate_generation_state(stable_key: str, generation_id: str) -> None:
    """Merge state written under generation_id into the stable conversation file."""
    if not stable_key or not generation_id or stable_key == generation_id:
        return

    gen_path = state_path(generation_id)
    stable_path = state_path(stable_key)
    if not os.path.isfile(gen_path):
        return

    try:
        with open(gen_path, encoding="utf-8") as fh:
            gen_st = json.load(fh)
    except (json.JSONDecodeError, OSError):
        return

    if os.path.isfile(stable_path):
        try:
            with open(stable_path, encoding="utf-8") as fh:
                stable_st = json.load(fh)
        except (json.JSONDecodeError, OSError):
            stable_st = default_state()
    else:
        stable_st = default_state()

    for key in ("hot", "search", "repo_profile"):
        if gen_st.get(key):
            stable_st[key] = True
    if gen_st.get("required_repo") and not stable_st.get("required_repo"):
        stable_st["required_repo"] = gen_st["required_repo"]
    if gen_st.get("last_generation_id"):
        stable_st["last_generation_id"] = gen_st["last_generation_id"]

    _normalize_repo_profile(stable_st)
    save_state(stable_key, stable_st)

    try:
        os.remove(gen_path)
    except OSError:
        pass


def state_path(conversation_id: str) -> str:
    os.makedirs(STATE_DIR, exist_ok=True)
    safe = conversation_id.replace("/", "_")
    return os.path.join(STATE_DIR, f"{safe}.json")


def _normalize_repo_profile(st: dict[str, Any]) -> None:
    if not st.get("required_repo"):
        st["repo_profile"] = True


def load_state(conversation_id: str, generation_id: str = "") -> dict[str, Any]:
    if not conversation_id:
        return default_state()
    path = state_path(conversation_id)
    if not os.path.isfile(path):
        st = default_state()
    else:
        try:
            with open(path, encoding="utf-8") as fh:
                st = json.load(fh)
        except (json.JSONDecodeError, OSError):
            st = default_state()

    for key, val in default_state().items():
        st.setdefault(key, val)

    _normalize_repo_profile(st)

    # New user message in the same chat: keep hot, refresh per-message checks.
    if generation_id and st.get("last_generation_id") != generation_id:
        st["search"] = False
        if st.get("required_repo"):
            st["repo_profile"] = False
        st["last_generation_id"] = generation_id
        _normalize_repo_profile(st)

    return st


def save_state(conversation_id: str, st: dict[str, Any]) -> None:
    if not conversation_id:
        return
    _normalize_repo_profile(st)
    with open(state_path(conversation_id), "w", encoding="utf-8") as fh:
        json.dump(st, fh)


def _load_pending_hot() -> dict[str, bool]:
    if not os.path.isfile(PENDING_HOT_FILE):
        return {}
    try:
        with open(PENDING_HOT_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _save_pending_hot(data: dict[str, bool]) -> None:
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(PENDING_HOT_FILE, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def _apply_pending_hot(data: dict[str, Any]) -> None:
    conversation_id = _stable_key(data)
    if not conversation_id:
        return

    pending = _load_pending_hot()
    if not pending:
        return

    session_id = str(data.get("session_id") or "")
    apply = False

    if session_id and pending.get(session_id):
        apply = True
        pending.pop(session_id, None)
    else:
        for sid, flagged in list(pending.items()):
            if flagged:
                apply = True
                pending.pop(sid, None)
                break

    if apply:
        st = load_state(conversation_id)
        st["hot"] = True
        save_state(conversation_id, st)

    _save_pending_hot(pending)


def set_message_context(data: dict[str, Any], prompt: str) -> dict[str, Any]:
    """beforeSubmitPrompt — record repo requirement for this user message."""
    conversation_id = conversation_key(data)
    generation_id = str(data.get("generation_id") or "")
    if not conversation_id:
        return default_state()

    _apply_pending_hot(data)

    st = load_state(conversation_id, generation_id)
    repo = detect_repo_from_prompt(prompt)
    st["required_repo"] = repo
    st["repo_profile"] = not bool(repo)
    # memory-load injects hot.md at sessionStart — treat as satisfied for every message
    st["hot"] = True
    save_state(conversation_id, st)
    _record_aliases(data, conversation_id)
    return st


def mark_session_hot(data: dict[str, Any]) -> None:
    """sessionStart injects hot.md excerpt — counts as hot for the conversation."""
    conversation_id = str(data.get("conversation_id") or "")
    session_id = str(data.get("session_id") or "")

    if conversation_id:
        st = load_state(conversation_id)
        st["hot"] = True
        save_state(conversation_id, st)
        return

    if session_id:
        pending = _load_pending_hot()
        pending[session_id] = True
        _save_pending_hot(pending)


def _debug_log(event: str, **fields: Any) -> None:
    if not os.environ.get("BRAIN_GATE_DEBUG"):
        return
    os.makedirs(STATE_DIR, exist_ok=True)
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "event": event,
        **fields,
    }
    try:
        with open(DEBUG_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, default=str) + "\n")
    except OSError:
        pass


def _blob(tool_name: str, tool_input: dict[str, Any]) -> str:
    return json.dumps({"tool_name": tool_name, "tool_input": tool_input}, default=str).lower()


def _extract_path(tool_input: dict[str, Any]) -> str:
    for key in ("path", "file_path", "filepath"):
        val = tool_input.get(key)
        if isinstance(val, str):
            return val
    args = tool_input.get("arguments")
    if isinstance(args, dict):
        val = args.get("path")
        if isinstance(val, str):
            return val
    raw = tool_input.get("_raw")
    if isinstance(raw, str):
        return raw
    return ""


def _extract_target_directory(tool_input: dict[str, Any]) -> str:
    for key in ("target_directory", "targetDirectory"):
        val = tool_input.get(key)
        if isinstance(val, str):
            return val
    return ""


def repo_slug_from_path(path: str) -> str | None:
    if not path:
        return None
    normalized = path.replace("\\", "/")
    m = re.search(r"(?:^|/)Repos/([^/]+)\.md$", normalized, re.I)
    if m:
        return normalize_repo_slug(m.group(1))
    return None


def repo_slug_from_tool(tool_name: str, tool_input: dict[str, Any]) -> str | None:
    path = _extract_path(tool_input)
    slug = repo_slug_from_path(path)
    if slug:
        return slug

    blob = _blob(tool_name, tool_input)
    m = re.search(r"repos/([^/\"']+)\.md", blob, re.I)
    if m:
        return normalize_repo_slug(m.group(1))
    return None


def _path_in_vault(path: str) -> bool:
    if not path:
        return False
    try:
        real = os.path.realpath(path)
        root = vault_root()
        return real == root or real.startswith(root + os.sep)
    except OSError:
        return "obsidian-vault" in path.replace("\\", "/")


def _tool_targets_vault(tool_name: str, tool_input: dict[str, Any]) -> bool:
    path = _extract_path(tool_input)
    if _path_in_vault(path):
        return True
    target = _extract_target_directory(tool_input)
    if _path_in_vault(target):
        return True
    return False


def _is_hot_path(path: str, blob: str) -> bool:
    if path.rstrip("/").endswith("hot.md") or path == "hot.md":
        return True
    return "hot.md" in blob


def _mcp_tool_name(tool_input: dict[str, Any]) -> str:
    for key in ("toolName", "tool_name", "toolname"):
        val = tool_input.get(key)
        if isinstance(val, str):
            return val.lower()
    return ""


def _mcp_server(tool_input: dict[str, Any]) -> str:
    return str(tool_input.get("server") or "").lower()


def is_brain_access_tool(tool_name: str, tool_input: dict[str, Any]) -> bool:
    """Vault + Open Brain access — always allowed (even during bootstrap)."""
    blob = _blob(tool_name, tool_input)
    tn = tool_name.lower()
    mcp_tool = _mcp_tool_name(tool_input)
    mcp_server = _mcp_server(tool_input)

    if "open-brain" in blob or "open_brain" in blob:
        return True
    if tn.split("__")[-1] in ("memory_search", "memory_get_user_model"):
        return True
    if "user-obsidian" in blob or ("obsidian" in blob and "mcp" in blob):
        return True
    if tn.startswith("mcp:") and ("vault_" in tn or "search_" in tn or "obsidian" in blob):
        return True
    if any(marker in blob for marker in VAULT_MCP_MARKERS):
        return True
    if "search_thoughts" in blob or "list_thoughts" in blob or "capture_thought" in blob:
        return True

    if tn in ("callmcptool", "call_mcp_tool"):
        if "obsidian" in mcp_server or "open-brain" in mcp_server:
            return True
        if mcp_tool in VAULT_MCP_MARKERS or mcp_tool in (
            "search_thoughts",
            "list_thoughts",
            "capture_thought",
        ):
            return True

    path = _extract_path(tool_input) or str(tool_input.get("path") or "")

    if tn == "read" and _path_in_vault(path):
        return True

    if tn in ("write", "strreplace") and _path_in_vault(path):
        return True

    return False


def is_codebase_tool(tool_name: str, tool_input: dict[str, Any]) -> bool:
    """Tools that explore or change code outside the vault — gated until bootstrap done."""
    tn = tool_name.lower()

    if _tool_targets_vault(tool_name, tool_input):
        return False

    gated = {
        "shell",
        "grep",
        "glob",
        "semanticsearch",
        "task",
        "write",
        "delete",
        "strreplace",
        "editnotebook",
        "applypatch",
        # Claude Code names
        "bash",
        "edit",
        "multiedit",
        "notebookedit",
        "agent",
    }
    if tn in gated:
        return True
    if tn == "read":
        return True
    return False


def classify_brain_tool(tool_name: str, tool_input: dict[str, Any]) -> str | None:
    """Return 'hot', 'search', 'repo', or None — for bootstrap progress tracking."""
    blob = _blob(tool_name, tool_input)
    tn = tool_name.lower()
    mcp_tool = _mcp_tool_name(tool_input)

    if (
        "search_thoughts" in blob
        or "list_thoughts" in blob
        or mcp_tool in ("search_thoughts", "list_thoughts")
        # NOVA's memory (Claude: mcp__<server>__memory_search)
        or "memory_search" in tn
        or mcp_tool == "memory_search"
    ):
        return "search"

    vault_read = (
        "vault_read" in blob
        or "vault_read" in tn
        or mcp_tool == "vault_read"
        or (tn.startswith("mcp:") and "vault_read" in tn)
    )
    if vault_read:
        path = _extract_path(tool_input)
        args = tool_input.get("arguments")
        if isinstance(args, dict):
            path = path or str(args.get("path") or "")
        if _is_hot_path(path, blob):
            return "hot"
        if repo_slug_from_path(path):
            return "repo"

    if tn == "read":
        path = _extract_path(tool_input)
        if _is_hot_path(path, blob) and (_path_in_vault(path) or "obsidian-vault" in path):
            return "hot"
        if repo_slug_from_path(path):
            return "repo"

    if tn in ("callmcptool", "call_mcp_tool") and mcp_tool == "vault_read":
        path = _extract_path(tool_input)
        args = tool_input.get("arguments")
        if isinstance(args, dict):
            path = path or str(args.get("path") or "")
        if _is_hot_path(path, blob):
            return "hot"
        if repo_slug_from_path(path):
            return "repo"

    return None


def classify_brain_output(tool_output: Any) -> str | None:
    if tool_output is None:
        return None
    if isinstance(tool_output, dict):
        blob = json.dumps(tool_output, default=str).lower()
    else:
        blob = str(tool_output).lower()
    if "search_thoughts" in blob or ("found" in blob and "thought(s)" in blob):
        return "search"
    if ("hot cache" in blob or '"path": "hot.md"' in blob or '"path":"hot.md"' in blob) and (
        "hot.md" in blob or "ai-brain" in blob
    ):
        return "hot"
    return None


def repo_slug_from_output(tool_output: Any) -> str | None:
    if tool_output is None:
        return None
    if isinstance(tool_output, dict):
        blob = json.dumps(tool_output, default=str)
    else:
        blob = str(tool_output)
    m = re.search(r"Repos/([^/\"']+)\.md", blob, re.I)
    if m:
        return normalize_repo_slug(m.group(1))
    return None


def _mark_repo_profile(st: dict[str, Any], slug: str | None) -> None:
    required = st.get("required_repo") or ""
    if slug and required and slug == normalize_repo_slug(required):
        st["repo_profile"] = True


def update_state_from_tool(data: dict[str, Any], tool_name: str, tool_input: dict[str, Any]) -> dict[str, Any]:
    conversation_id = conversation_key(data)
    generation_id = str(data.get("generation_id") or "")
    if not conversation_id:
        return default_state()

    st = load_state(conversation_id, generation_id)

    kind = classify_brain_tool(tool_name, tool_input)
    if kind == "hot":
        st["hot"] = True
    if kind == "search":
        st["search"] = True

    slug = repo_slug_from_tool(tool_name, tool_input)
    if kind == "repo" or slug:
        _mark_repo_profile(st, slug)

    save_state(conversation_id, st)
    return st


def update_state_from_output(data: dict[str, Any], tool_output: Any) -> dict[str, Any]:
    conversation_id = conversation_key(data)
    generation_id = str(data.get("generation_id") or "")
    if not conversation_id:
        return default_state()

    st = load_state(conversation_id, generation_id)

    kind = classify_brain_output(tool_output)
    if kind == "hot":
        st["hot"] = True
    if kind == "search":
        st["search"] = True

    slug = repo_slug_from_output(tool_output)
    _mark_repo_profile(st, slug)

    save_state(conversation_id, st)
    return st


def apply_brain_mark(data: dict[str, Any], kind: str | None) -> dict[str, Any]:
    conversation_id = conversation_key(data)
    generation_id = str(data.get("generation_id") or "")
    if not conversation_id or not kind:
        return load_state(conversation_id, generation_id)
    st = load_state(conversation_id, generation_id)
    st[kind] = True
    save_state(conversation_id, st)
    return st


def bootstrap_complete(st: dict[str, Any]) -> bool:
    _normalize_repo_profile(st)
    if not st.get("hot") or not st.get("search"):
        return False
    if st.get("required_repo") and not st.get("repo_profile"):
        return False
    return True


def missing_bootstrap_items(st: dict[str, Any]) -> list[str]:
    _normalize_repo_profile(st)
    missing: list[str] = []
    if not st.get("hot"):
        missing.append("Read hot.md (Obsidian vault_read, or Read the file in the vault)")
    if not st.get("search"):
        if st.get("hot"):
            missing.append(
                "Memory search for THIS follow-up message — memory_search (NOVA's memory tools) "
                "(or Open Brain search_thoughts); hot already satisfied"
            )
        else:
            missing.append(
                "Memory search for this message — memory_search (NOVA's memory tools) "
                "(or Open Brain search_thoughts); required again on each follow-up"
            )
    required = st.get("required_repo") or ""
    if required and not st.get("repo_profile"):
        missing.append(f"Read Repos/{required}.md (Obsidian vault_read) — repo named in your message")
    return missing


def gate_decision(data: dict[str, Any], tool_name: str, tool_input: dict[str, Any]) -> dict[str, str]:
    key = conversation_key(data)
    st_before = load_state(key, str(data.get("generation_id") or ""))
    st = update_state_from_tool(data, tool_name, tool_input)

    if is_brain_access_tool(tool_name, tool_input):
        _debug_log("allow_brain", key=key, tool=tool_name, state=st)
        return {"permission": "allow"}

    missing = missing_bootstrap_items(st)
    mode = gate_mode()

    if bootstrap_complete(st):
        _debug_log("allow_complete", key=key, tool=tool_name, state=st, mode=mode)
        return {"permission": "allow"}

    if not is_codebase_tool(tool_name, tool_input):
        _debug_log("allow_non_codebase", key=key, tool=tool_name, state=st, mode=mode)
        return {"permission": "allow"}

    if mode == "advisory":
        _debug_log("advisory", key=key, tool=tool_name, state=st, missing=missing)
        if missing:
            agent_message = (
                "Brain read reminder (non-blocking — tools allowed):\n"
                + "\n".join(f"- {item}" for item in missing)
                + "\n\nComplete the brain cascade when you can; vault/Open Brain tools are always allowed."
            )
            return {"permission": "allow", "agent_message": agent_message}
        return {"permission": "allow"}

    _debug_log(
        "deny",
        key=key,
        tool=tool_name,
        state_before=st_before,
        state=st,
        missing=missing,
        mode=mode,
    )
    agent_message = (
        "Brain read gate — complete before codebase edits/search:\n"
        + "\n".join(f"- {item}" for item in missing)
        + "\n\nVault/Obsidian/Open Brain tools are always allowed. "
        "On follow-up messages, run search_thoughts again for the new topic before editing code."
    )
    return {"permission": "deny", "agent_message": agent_message}
