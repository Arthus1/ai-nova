#!/usr/bin/env python3
"""Unit tests for brain_read_lib gate logic."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest

HOOKS_DIR = os.path.dirname(os.path.abspath(__file__))
if HOOKS_DIR not in sys.path:
    sys.path.insert(0, HOOKS_DIR)

import brain_read_lib as lib  # noqa: E402


class BrainReadLibTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.mkdtemp()
        self._orig_state = lib.STATE_DIR
        self._orig_gate_mode = os.environ.get("BRAIN_GATE_MODE")
        os.environ["BRAIN_GATE_MODE"] = "enforce"
        lib.STATE_DIR = self._tmpdir
        lib.PENDING_HOT_FILE = os.path.join(self._tmpdir, "session_pending_hot.json")
        lib.ALIASES_FILE = os.path.join(self._tmpdir, "aliases.json")
        lib.DEBUG_LOG = os.path.join(self._tmpdir, "debug.log")
        os.environ["KB_DIR"] = self._tmpdir
        self.vault = self._tmpdir

    def tearDown(self) -> None:
        lib.STATE_DIR = self._orig_state
        lib.PENDING_HOT_FILE = os.path.join(self._orig_state, "session_pending_hot.json")
        lib.ALIASES_FILE = os.path.join(self._orig_state, "aliases.json")
        lib.DEBUG_LOG = os.path.join(self._orig_state, "debug.log")
        os.environ.pop("KB_DIR", None)
        if self._orig_gate_mode is None:
            os.environ.pop("BRAIN_GATE_MODE", None)
        else:
            os.environ["BRAIN_GATE_MODE"] = self._orig_gate_mode
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def _payload(self, **kwargs: object) -> dict:
        base = {
            "conversation_id": "conv-1",
            "generation_id": "gen-1",
            "session_id": "sess-1",
        }
        base.update(kwargs)
        return base

    def test_new_conversation_denies_grep(self) -> None:
        os.environ["BRAIN_GATE_MODE"] = "enforce"
        data = self._payload()
        decision = lib.gate_decision(data, "Grep", {"pattern": "foo", "path": "/tmp"})
        self.assertEqual(decision["permission"], "deny")

    def test_advisory_mode_allows_grep_without_bootstrap(self) -> None:
        os.environ["BRAIN_GATE_MODE"] = "advisory"
        data = self._payload()
        decision = lib.gate_decision(data, "Grep", {"pattern": "foo", "path": "/tmp"})
        self.assertEqual(decision["permission"], "allow")
        self.assertIn("agent_message", decision)

    def test_hot_and_search_allow_grep(self) -> None:
        data = self._payload()
        lib.save_state("conv-1", {"hot": True, "search": True, "repo_profile": True, "required_repo": "", "last_generation_id": "gen-1"})
        decision = lib.gate_decision(data, "Grep", {"pattern": "foo", "path": "/tmp"})
        self.assertEqual(decision["permission"], "allow")

    def test_search_thoughts_marks_and_allows(self) -> None:
        data = self._payload()
        lib.save_state("conv-1", {"hot": True, "search": False, "repo_profile": True, "required_repo": "", "last_generation_id": "gen-1"})
        tool_input = {"server": "user-open-brain", "toolName": "search_thoughts", "arguments": {"query": "test"}}
        decision = lib.gate_decision(data, "CallMcpTool", tool_input)
        self.assertEqual(decision["permission"], "allow")
        st = lib.load_state("conv-1")
        self.assertTrue(st["search"])

    def test_repo_named_requires_profile(self) -> None:
        data = self._payload()
        lib.set_message_context({**data, "prompt": "fix @web-app foo"}, "fix @web-app foo")
        lib.save_state("conv-1", {"hot": True, "search": True, "repo_profile": False, "required_repo": "web-app", "last_generation_id": "gen-1"})
        decision = lib.gate_decision(data, "Grep", {"pattern": "foo"})
        self.assertEqual(decision["permission"], "deny")

    def test_follow_up_resets_search(self) -> None:
        lib.save_state("conv-1", {"hot": True, "search": True, "repo_profile": True, "required_repo": "", "last_generation_id": "gen-1"})
        st = lib.load_state("conv-1", "gen-2")
        self.assertFalse(st["search"])
        self.assertTrue(st["hot"])

    def test_glob_vault_target_not_gated(self) -> None:
        data = self._payload()
        lib.save_state("conv-1", {"hot": False, "search": False, "repo_profile": True, "required_repo": "", "last_generation_id": "gen-1"})
        tool_input = {"glob_pattern": "Repos/*.md", "target_directory": self.vault}
        self.assertFalse(lib.is_codebase_tool("Glob", tool_input))

    def test_conversation_id_migrates_generation_state(self) -> None:
        lib.save_state("gen-early", {"hot": True, "search": True, "repo_profile": True, "required_repo": "", "last_generation_id": "gen-early"})
        data = self._payload(conversation_id="conv-stable", generation_id="gen-early")
        key = lib.conversation_key(data)
        self.assertEqual(key, "conv-stable")
        st = lib.load_state(key)
        self.assertTrue(st["hot"])
        self.assertTrue(st["search"])
        self.assertFalse(os.path.isfile(lib.state_path("gen-early")))

    def test_empty_required_repo_forces_profile_true(self) -> None:
        st = lib.load_state("conv-x")
        st["required_repo"] = ""
        st["repo_profile"] = False
        lib.save_state("conv-x", st)
        loaded = lib.load_state("conv-x")
        self.assertTrue(loaded["repo_profile"])

    def test_set_message_context_marks_hot(self) -> None:
        data = self._payload()
        st = lib.set_message_context({**data, "prompt": "hello"}, "hello")
        self.assertTrue(st["hot"])

    def test_pending_hot_applied_on_first_message(self) -> None:
        lib.mark_session_hot({"session_id": "sess-only"})
        data = self._payload(conversation_id="conv-new", session_id="sess-only")
        lib.set_message_context({**data, "prompt": "hello"}, "hello")
        st = lib.load_state("conv-new")
        self.assertTrue(st["hot"])

    def test_follow_up_without_conversation_id_uses_session(self) -> None:
        lib.save_state(
            "session:sess-1",
            {
                "hot": True,
                "search": True,
                "repo_profile": True,
                "required_repo": "",
                "last_generation_id": "gen-1",
            },
        )
        data = {"session_id": "sess-1", "generation_id": "gen-2"}
        lib.set_message_context({**data, "prompt": "follow up question"}, "follow up question")
        st = lib.load_state("session:sess-1", "gen-2")
        self.assertTrue(st["hot"])
        self.assertFalse(st["search"])

    def test_generation_id_alias_resolves_to_conversation(self) -> None:
        lib.save_state(
            "conv-stable",
            {
                "hot": True,
                "search": True,
                "repo_profile": True,
                "required_repo": "",
                "last_generation_id": "gen-1",
            },
        )
        aliases = {"gen:gen-follow": "conv-stable"}
        with open(lib.ALIASES_FILE, "w", encoding="utf-8") as fh:
            json.dump(aliases, fh)
        data = {"generation_id": "gen-follow"}
        key = lib.conversation_key(data)
        self.assertEqual(key, "conv-stable")
        st = lib.load_state(key, "gen-follow")
        self.assertTrue(st["hot"])
        self.assertFalse(st["search"])


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(BrainReadLibTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
