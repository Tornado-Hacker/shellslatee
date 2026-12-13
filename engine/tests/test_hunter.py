"""Hunter Mode: workspace, scope, rate limit, ledger, credentials, skills, plugins.

The assertions that matter most are the refusals. A hunter layer that green-lights
``evilexample.com`` because it ends with ``example.com`` is worse than no layer at
all, so the scope tests are written as attacks on the matcher, not as a happy path.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from shellslatee_engine.hunter import (
    captcha,
    credentials,
    frontmatter,
    gate,
    hotplug,
    ledger,
    ratelimit,
    resume,
    scope,
    skills,
    tempmail,
    workspace,
)


class VaultCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()
        ratelimit.reset()

    def hunt(self, **scope_kwargs) -> dict:
        payload = {
            "mode": "hunter",
            "scope": {
                "allowed_domains": scope_kwargs.get("allowed_domains", ["example.com"]),
                "out_of_scope": scope_kwargs.get("out_of_scope", []),
                "asset_types": [],
                "banned_tests": [],
            },
            "rate_limit": scope_kwargs.get("rate_limit", {}),
        }
        return workspace.save_workspace(self.vault, payload)


class WorkspaceTest(VaultCase):
    def test_missing_file_reads_as_study_and_creates_nothing(self) -> None:
        self.assertEqual(workspace.mode(self.vault), "study")
        self.assertFalse(workspace.is_hunter(self.vault))
        self.assertFalse(workspace.workspace_path(self.vault).exists())

    def test_default_scope_is_empty(self) -> None:
        config = workspace.load_workspace(self.vault)
        self.assertEqual(config["scope"]["allowed_domains"], [])
        self.assertEqual(config["scope"]["out_of_scope"], [])

    def test_save_round_trips_and_normalizes(self) -> None:
        workspace.save_workspace(
            self.vault,
            {
                "mode": "HUNTER",
                "scope": {"allowed_domains": [" a.com ", "a.com", "", 42]},
                "rate_limit": {"requests_per_minute": 9999, "concurrency": 0, "delay_ms": -5},
            },
        )
        config = workspace.load_workspace(self.vault)
        self.assertEqual(config["mode"], "hunter")
        self.assertEqual(config["scope"]["allowed_domains"], ["a.com"])
        self.assertEqual(config["rate_limit"]["requests_per_minute"], 600)
        self.assertEqual(config["rate_limit"]["concurrency"], 1)
        self.assertEqual(config["rate_limit"]["delay_ms"], 0)

    def test_malformed_json_degrades_to_defaults(self) -> None:
        path = workspace.workspace_path(self.vault)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        self.assertEqual(workspace.mode(self.vault), "study")

    def test_unknown_mode_falls_back_to_study(self) -> None:
        workspace.save_workspace(self.vault, {"mode": "chaos"})
        self.assertEqual(workspace.mode(self.vault), "study")

    def test_ensure_workspace_does_not_clobber(self) -> None:
        self.hunt()
        before = workspace.workspace_path(self.vault).read_text(encoding="utf-8")
        workspace.ensure_workspace(self.vault, mode="study")
        self.assertEqual(before, workspace.workspace_path(self.vault).read_text(encoding="utf-8"))


class ScopeTest(VaultCase):
    def test_study_mode_is_always_allowed(self) -> None:
        self.assertTrue(scope.validate_scope("http://169.254.169.254/latest/meta-data/", self.vault))

    def test_empty_scope_is_a_no_op(self) -> None:
        workspace.save_workspace(self.vault, {"mode": "hunter"})
        self.assertTrue(scope.validate_scope("https://anything.example.net", self.vault))

    def test_allow_list_accepts_apex_and_subdomains(self) -> None:
        self.hunt()
        for target in (
            "https://example.com",
            "https://api.example.com/x",
            "http://deep.eu.example.com:8443/path",
        ):
            self.assertTrue(scope.validate_scope(target, self.vault), target)

    def test_suffix_confusion_is_denied(self) -> None:
        self.hunt()
        for target in (
            "https://evilexample.com",          # prefix, no dot boundary
            "https://example.com.evil.io",      # suffix after
            "https://notexample.com",
            "https://example.commercial.net",
        ):
            self.assertFalse(scope.validate_scope(target, self.vault), target)

    def test_out_of_scope_beats_allow_list(self) -> None:
        self.hunt(out_of_scope=["admin.example.com"])
        self.assertFalse(scope.validate_scope("https://admin.example.com/", self.vault))
        self.assertTrue(scope.validate_scope("https://api.example.com/", self.vault))

    def test_wildcard_does_not_match_apex(self) -> None:
        self.hunt(allowed_domains=["*.example.com"])
        self.assertTrue(scope.validate_scope("https://api.example.com", self.vault))
        self.assertFalse(scope.validate_scope("https://example.com", self.vault))

    def test_non_http_schemes_are_denied(self) -> None:
        self.hunt()
        for target in ("file:///etc/passwd", "gopher://example.com/", "ftp://example.com/"):
            self.assertFalse(scope.validate_scope(target, self.vault), target)

    def test_metadata_and_loopback_are_denied(self) -> None:
        self.hunt()
        for target in (
            "http://169.254.169.254/latest/meta-data/",
            "http://127.0.0.1:8080/",
            "http://10.0.0.5/",
            "http://[::1]/",
            "http://0.0.0.0/",
        ):
            self.assertFalse(scope.validate_scope(target, self.vault), target)

    def test_exact_ip_allow_is_honoured(self) -> None:
        self.hunt(allowed_domains=["203.0.113.9"])
        self.assertTrue(scope.validate_scope("http://203.0.113.9/", self.vault))
        self.assertFalse(scope.validate_scope("http://203.0.113.10/", self.vault))

    def test_deny_list_only_allows_the_rest(self) -> None:
        self.hunt(allowed_domains=[], out_of_scope=["bad.example.com"])
        self.assertTrue(scope.validate_scope("https://ok.example.com", self.vault))
        self.assertFalse(scope.validate_scope("https://bad.example.com", self.vault))

    def test_explain_reports_reason(self) -> None:
        self.hunt()
        self.assertEqual(scope.explain("https://evilexample.com", self.vault)["reason"], "not-in-allow-list")
        self.assertEqual(scope.explain("http://127.0.0.1", self.vault)["reason"], "internal-address")
        self.assertEqual(scope.explain("https://example.com", self.vault)["reason"], "allowed")

    def test_garbage_never_raises(self) -> None:
        self.hunt()
        for target in ("", "   ", "http://", "http://[::", None):
            self.assertFalse(scope.validate_scope(target, self.vault))  # type: ignore[arg-type]


class RateLimitTest(unittest.TestCase):
    def test_null_limiter_does_nothing(self) -> None:
        limiter = ratelimit.NullRateLimiter()
        with limiter.acquire():
            pass
        self.assertEqual(limiter.snapshot(), {"mode": "study", "unlimited": True})

    def test_window_slides_and_sleeps(self) -> None:
        slept: list[float] = []
        clock = {"now": 0.0}
        limiter = ratelimit.RateLimiter(
            requests_per_minute=2,
            concurrency=1,
            delay_ms=0,
            clock=lambda: clock["now"],
            sleeper=slept.append,
            logger=lambda _: None,
        )
        limiter.wait()
        limiter.release()
        clock["now"] = 1.0
        limiter.wait()
        limiter.release()
        clock["now"] = 2.0
        # Third request inside the window must wait for the first to age out.
        clock_before = clock["now"]

        def sleeper(seconds: float) -> None:
            slept.append(seconds)
            clock["now"] += seconds

        limiter._sleep = sleeper  # noqa: SLF001 - deterministic clock injection
        limiter.wait()
        limiter.release()
        self.assertTrue(slept, "the window must throttle the third request")
        self.assertGreater(clock["now"], clock_before)

    def test_delay_floor_is_applied(self) -> None:
        slept: list[float] = []
        clock = {"now": 0.0}
        limiter = ratelimit.RateLimiter(
            requests_per_minute=100,
            concurrency=1,
            delay_ms=500,
            clock=lambda: clock["now"],
            sleeper=lambda seconds: (slept.append(seconds), clock.__setitem__("now", clock["now"] + seconds)),
            logger=lambda _: None,
        )
        limiter.wait()
        limiter.release()
        clock["now"] = 0.1
        limiter.wait()
        limiter.release()
        self.assertTrue(slept, "delay_ms must introduce a floor between requests")
        self.assertAlmostEqual(sum(slept), 0.4, places=2)

    def test_hunter_vault_gets_a_real_limiter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            workspace.save_workspace(vault, {"mode": "hunter", "rate_limit": {"requests_per_minute": 5}})
            limiter = ratelimit.for_vault(vault)
            self.assertIsInstance(limiter, ratelimit.RateLimiter)
            self.assertEqual(limiter.requests_per_minute, 5)
            self.assertIs(limiter, ratelimit.for_vault(vault), "limiters are cached per vault")


class LedgerTest(VaultCase):
    def test_append_is_durable_and_ordered(self) -> None:
        first = ledger.append_entry(self.vault, action="http_probe", result_summary="ok")
        second = ledger.append_entry(self.vault, action="dirb", result_summary="ok")
        rows = ledger.read_entries(self.vault)
        self.assertEqual([row["action_id"] for row in rows], [first["action_id"], second["action_id"]])
        # fsync already happened; the file must parse line by line right now.
        raw = ledger.log_path(self.vault).read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(raw), 2)
        self.assertTrue(all(json.loads(line) for line in raw))

    def test_large_output_is_spilled_to_a_reference(self) -> None:
        entry = ledger.append_entry(
            self.vault, action="fetch", full_output={"body": "x" * 5000}
        )
        self.assertIsNotNone(entry["result_ref"])
        self.assertTrue(Path(entry["result_ref"]).is_file())
        self.assertNotIn("x" * 5000, ledger.log_path(self.vault).read_text(encoding="utf-8"))

    def test_status_update_folds_without_rewriting(self) -> None:
        entry = ledger.append_entry(self.vault, action="captcha_gate", status="blocked", reason="captcha")
        before = ledger.log_path(self.vault).read_text(encoding="utf-8")
        ledger.mark_unblocked(self.vault, entry["action_id"], "solved by hand")
        after = ledger.log_path(self.vault).read_text(encoding="utf-8")
        self.assertTrue(after.startswith(before), "the original line is never rewritten")
        resolved = ledger.find(self.vault, entry["action_id"])
        self.assertEqual(resolved["status"], "success")
        self.assertEqual(ledger.pending(self.vault), [])

    def test_pending_lists_blocked_and_awaiting_approval(self) -> None:
        ledger.append_entry(self.vault, action="a", status="blocked", reason="2fa")
        ledger.append_entry(self.vault, action="b", status="awaiting_approval", reason="manual_consent")
        ledger.append_entry(self.vault, action="c", status="success")
        self.assertEqual([row["action"] for row in ledger.pending(self.vault)], ["a", "b"])

    def test_unknown_vocabulary_is_coerced(self) -> None:
        entry = ledger.append_entry(self.vault, action="x", phase="nonsense", status="banana", reason="mystery")
        self.assertEqual(entry["phase"], "recon")
        self.assertEqual(entry["status"], "failed")
        self.assertEqual(entry["reason"], "unknown_challenge")

    def test_rollup_summarizes_and_advances_offset(self) -> None:
        for index in range(30):
            ledger.append_entry(
                self.vault,
                action="http_probe" if index % 2 else "dirb",
                phase="recon" if index % 3 else "scanning",
                inputs={"target": f"https://host{index % 4}.example.com"},
                result_summary=f"probe {index}",
            )
        record = ledger.maybe_rollup(self.vault, max_bytes=1, keep_tail=5)
        self.assertIsNotNone(record)
        summary_path = Path(record["path"])
        self.assertTrue(summary_path.is_file())
        body = summary_path.read_text(encoding="utf-8")
        self.assertIn("# Hunt summary", body)
        self.assertIn("## Phases", body)
        self.assertIn("http_probe", body)
        # Nothing left to roll up past the tail.
        self.assertIsNone(ledger.maybe_rollup(self.vault, max_bytes=1, keep_tail=5))
        self.assertEqual(len(ledger.unsummarized(self.vault)), 5)

    def test_log_is_appended_fresh_each_entry(self) -> None:
        """An entry must survive a process that never flushes anything else."""
        entry = ledger.append_entry(self.vault, action="probe", result_summary="partial")
        seen = {}
        with ledger.log_path(self.vault).open(encoding="utf-8") as stream:
            for line in stream:
                if line.strip():
                    seen.update(json.loads(line))
        self.assertEqual(seen["action_id"], entry["action_id"])


class GateTest(VaultCase):
    def test_study_mode_runs_unwrapped(self) -> None:
        result = gate.execute(self.vault, action="http_probe", function=lambda: {"ok": True})
        self.assertEqual(result["result"], {"ok": True})
        self.assertIsNone(result["entry"])
        self.assertEqual(ledger.read_entries(self.vault), [])

    def test_hunter_mode_records_success(self) -> None:
        self.hunt()
        result = gate.execute(
            self.vault,
            action="http_probe",
            phase="recon",
            function=lambda: {"status": 200},
            target="https://api.example.com/",
        )
        self.assertEqual(result["result"], {"status": 200})
        self.assertIsNotNone(result["entry"])
        rows = ledger.read_entries(self.vault)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "success")
        self.assertEqual(rows[0]["input"]["target"], "https://api.example.com/")

    def test_out_of_scope_is_skipped_not_run(self) -> None:
        self.hunt()
        ran = {"count": 0}

        def explode() -> None:
            ran["count"] += 1

        with self.assertRaises(gate.GateError) as caught:
            gate.execute(self.vault, action="http_probe", function=explode, target="https://evilexample.com/")
        self.assertEqual(caught.exception.reason, "scope")
        self.assertEqual(ran["count"], 0)
        self.assertEqual(ledger.read_entries(self.vault)[0]["status"], "skipped")

    def test_approval_required_blocks_until_noted(self) -> None:
        self.hunt()
        with self.assertRaises(gate.GateError) as caught:
            gate.execute(self.vault, action="sqlmap_run", function=lambda: 1, target="https://example.com")
        self.assertEqual(caught.exception.reason, "manual_consent")
        self.assertFalse(gate.has_approval(self.vault, "sqlmap_run"))

        gate.note(self.vault, "approve", "operator signed off", approve_action="sqlmap_run")
        self.assertTrue(gate.has_approval(self.vault, "sqlmap_run"))
        result = gate.execute(self.vault, action="sqlmap_run", function=lambda: "ran", target="https://example.com")
        self.assertEqual(result["result"], "ran")

    def test_failure_is_recorded_then_reraised(self) -> None:
        self.hunt()

        def boom() -> None:
            raise RuntimeError("socket closed")

        with self.assertRaises(RuntimeError):
            gate.execute(self.vault, action="http_probe", function=boom, target="https://example.com")
        rows = ledger.read_entries(self.vault)
        self.assertEqual(rows[0]["status"], "failed")
        self.assertIn("socket closed", rows[0]["result_summary"])

    def test_missing_credential_blocks_before_the_call(self) -> None:
        self.hunt()
        credentials.register(self.vault, "token", kind="bearer")
        ran = {"count": 0}

        def explode() -> None:
            ran["count"] += 1

        with self.assertRaises(gate.GateError) as caught:
            gate.execute(
                self.vault,
                action="api_call",
                function=explode,
                target="https://example.com",
                credential="token",
            )
        self.assertEqual(caught.exception.reason, "credential")
        self.assertEqual(ran["count"], 0)

    def test_summary_is_bounded(self) -> None:
        self.hunt()
        gate.execute(
            self.vault, action="big", function=lambda: {"a": 1, "b": [1, 2, 3]}, target="https://example.com"
        )
        summary = ledger.read_entries(self.vault)[0]["result_summary"]
        self.assertLessEqual(len(summary), 400)


class CredentialTest(VaultCase):
    def setUp(self) -> None:
        super().setUp()
        self._saved = dict(os.environ)

    def tearDown(self) -> None:
        for key in [key for key in os.environ if key.startswith(credentials.ENV_PREFIX)]:
            del os.environ[key]
        os.environ.update(self._saved)
        super().tearDown()

    def test_register_stores_metadata_only(self) -> None:
        meta = credentials.register(self.vault, "api-token", kind="bearer", note="staging")
        self.assertEqual(meta["label"], "api-token")
        self.assertEqual(meta["kind"], "bearer")
        self.assertEqual(meta["expiry_state"], "unknown")
        text = credentials.registry_path(self.vault).read_text(encoding="utf-8")
        self.assertIn("api-token", text)
        self.assertNotIn("secret", text.lower().replace("assidel", ""))

    def test_secret_never_lands_in_the_registry(self) -> None:
        credentials.register(self.vault, "api-token", secret="top-secret-value")
        text = credentials.registry_path(self.vault).read_text(encoding="utf-8")
        self.assertNotIn("top-secret-value", text)

    def test_env_resolution(self) -> None:
        credentials.register(self.vault, "api-token")
        os.environ["SHELLSLATEE_CRED_API_TOKEN"] = "from-env"
        got = credentials.get(self.vault, "api-token")
        self.assertEqual(got["secret"], "from-env")
        self.assertEqual(got["source"], "env")

    def test_missing_secret_raises_with_the_env_name(self) -> None:
        credentials.register(self.vault, "api-token")
        with self.assertRaises(credentials.CredentialError) as caught:
            credentials.get(self.vault, "api-token")
        self.assertIn("SHELLSLATEE_CRED_API_TOKEN", str(caught.exception))

    def test_expired_credential_is_refused(self) -> None:
        credentials.register(self.vault, "old", secret="x", expires_at="2001-01-01T00:00:00Z")
        with self.assertRaises(credentials.CredentialError) as caught:
            credentials.get(self.vault, "old")
        self.assertIn("expired", str(caught.exception))

    def test_expiring_soon_is_flagged_for_resume(self) -> None:
        from datetime import datetime, timedelta, timezone

        soon = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat().replace("+00:00", "Z")
        credentials.register(self.vault, "soon", secret="x", expires_at=soon)
        rows = credentials.needs_attention(self.vault)
        self.assertEqual([row["label"] for row in rows], ["soon"])
        self.assertEqual(rows[0]["expiry_state"], "expiring")

    def test_bad_label_is_rejected(self) -> None:
        for label in ("", "a" * 65, "has/slash", "../etc/passwd"):
            with self.assertRaises(credentials.CredentialError):
                credentials.register(self.vault, label)

    def test_list_never_returns_a_secret(self) -> None:
        credentials.register(self.vault, "api-token", secret="hidden")
        rows = credentials.list_credentials(self.vault)
        for row in rows:
            self.assertNotIn("secret", row)

    def test_remove_clears_metadata(self) -> None:
        credentials.register(self.vault, "api-token")
        self.assertTrue(credentials.remove(self.vault, "api-token"))
        self.assertEqual(credentials.list_credentials(self.vault), [])

    def test_export_guard_blocks_credential_and_ledger_paths(self) -> None:
        for path in (
            "credentials.json",
            "notes/credentials.json",
            ".shellslatee/workspace.json",
            ".shellslatee/ledger/hunt_log.jsonl",
        ):
            with self.assertRaises(credentials.CredentialError):
                credentials.assert_not_exportable(path)
        for path in ("notes/idor.md", "cards/token.md"):
            credentials.assert_not_exportable(path)


class SkillsTest(VaultCase):
    def test_example_skill_round_trips(self) -> None:
        skills.write_example_skill(self.vault)
        listed = skills.list_skills(self.vault)
        self.assertEqual([row["name"] for row in listed], ["example-scope-check"])
        loaded = skills.load_skill(self.vault, "example-scope-check")
        self.assertIn("# Example skill", loaded["content"])
        self.assertEqual(loaded["source"], "vault")

    def test_traversal_names_are_rejected(self) -> None:
        skills.write_example_skill(self.vault)
        for name in ("../../etc/passwd", "/etc/passwd", "a/b", "a\\b", "..", ""):
            with self.assertRaises(skills.SkillError):
                skills.load_skill(self.vault, name)

    def test_vault_shadows_arsenal(self) -> None:
        arsenal = self.vault / "arsenal"
        (arsenal / "skills").mkdir(parents=True)
        (arsenal / "skills" / "shared.md").write_text(
            "---\nname: shared\ntrigger: arsenal version\n---\narsenal body\n", encoding="utf-8"
        )
        (self.vault / "skills").mkdir()
        (self.vault / "skills" / "shared.md").write_text(
            "---\nname: shared\ntrigger: vault version\n---\nvault body\n", encoding="utf-8"
        )
        workspace.save_workspace(self.vault, {"mode": "hunter", "global_arsenal": str(arsenal)})
        listed = skills.list_skills(self.vault)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["trigger"], "vault version")
        self.assertEqual(skills.load_skill(self.vault, "shared")["content"], "vault body")

    def test_skill_without_frontmatter_still_loads(self) -> None:
        (self.vault / "skills").mkdir()
        (self.vault / "skills" / "plain.md").write_text("just text\n", encoding="utf-8")
        listed = skills.list_skills(self.vault)
        self.assertEqual(listed[0]["name"], "plain")
        self.assertEqual(listed[0]["trigger"], "")

    def test_broken_frontmatter_is_skipped_not_fatal(self) -> None:
        (self.vault / "skills").mkdir()
        (self.vault / "skills" / "bad.md").write_text("---\nno colon here\n---\nbody\n", encoding="utf-8")
        (self.vault / "skills" / "good.md").write_text("---\nname: good\n---\nbody\n", encoding="utf-8")
        self.assertEqual([row["name"] for row in skills.list_skills(self.vault)], ["good"])


class FrontmatterTest(unittest.TestCase):
    def test_scalars_and_inline_lists(self) -> None:
        fields, body = frontmatter.parse(
            '---\nname: idor\ntrigger: "object refs"\nasset_types: [web, api]\n---\n# Body\n'
        )
        self.assertEqual(fields["name"], "idor")
        self.assertEqual(fields["trigger"], "object refs")
        self.assertEqual(fields["asset_types"], ["web", "api"])
        self.assertEqual(body, "# Body\n")

    def test_missing_frontmatter_returns_whole_text(self) -> None:
        fields, body = frontmatter.parse("hello\n")
        self.assertEqual(fields, {})
        self.assertEqual(body, "hello\n")


class HotplugTest(VaultCase):
    def test_scaffold_loads_and_calls(self) -> None:
        self.hunt()
        hotplug.scaffold(self.vault, "demo")
        self.assertEqual(hotplug.tool_names(self.vault), ["hello"])
        result = hotplug.call(self.vault, "hello", target="https://example.com", params={"x": 1})
        self.assertEqual(result["result"], {"target": "https://example.com", "params": {"x": 1}})
        self.assertEqual(ledger.read_entries(self.vault)[0]["action"], "plugin.demo.hello")

    def test_plugin_call_obeys_scope(self) -> None:
        self.hunt()
        hotplug.scaffold(self.vault, "demo")
        with self.assertRaises(gate.GateError):
            hotplug.call(self.vault, "hello", target="https://evilexample.com")

    def test_edit_is_picked_up_without_restart(self) -> None:
        self.hunt()
        path = hotplug.scaffold(self.vault, "demo")
        path.write_text(
            'def hi(**params):\n    return "v1"\n\nTOOLS = {"hi": hi}\n', encoding="utf-8"
        )
        self.assertIn("hi", hotplug.tool_names(self.vault))
        path.write_text(
            'def hi(**params):\n    return "v2"\n\nTOOLS = {"hi": hi}\n', encoding="utf-8"
        )
        os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 5))
        self.assertEqual(hotplug.call(self.vault, "hi")["result"], "v2")

    def test_broken_plugin_is_reported_not_fatal(self) -> None:
        self.hunt()
        hotplug.scaffold(self.vault, "demo")
        (hotplug.plugins_dir(self.vault) / "broken.py").write_text("TOOLS = {", encoding="utf-8")
        rows = {row["name"]: row for row in hotplug.list_plugins(self.vault)}
        self.assertIn("broken", rows)
        self.assertTrue(rows["broken"]["error"])
        self.assertEqual(hotplug.tool_names(self.vault), ["hello"], "a good plugin still loads")

    def test_deleted_plugin_disappears(self) -> None:
        self.hunt()
        path = hotplug.scaffold(self.vault, "demo")
        self.assertIn("hello", hotplug.tool_names(self.vault))
        path.unlink()
        self.assertEqual(hotplug.tool_names(self.vault), [])

    def test_unknown_tool_raises(self) -> None:
        self.hunt()
        with self.assertRaises(KeyError):
            hotplug.call(self.vault, "nope")


class CaptchaTest(unittest.TestCase):
    def test_extraction_is_alphanumeric_only(self) -> None:
        # A real answer is digit-bearing or a single alphanumeric token; prose
        # from a model thinking out loud must not be treated as an answer.
        self.assertEqual(captcha._normalize("The text is: A3F9."), "A3F9")
        self.assertEqual(captcha._normalize("I think the code is 4K2Q."), "4K2Q")
        self.assertEqual(captcha._normalize("Answer: 5821!"), "5821")

    def test_extraction_rejects_empty_and_prose(self) -> None:
        self.assertIsNone(captcha._normalize(""))
        self.assertIsNone(captcha._normalize("could not read"))
        self.assertIsNone(captcha._normalize(None))

    def test_solve_chain_keeps_every_failure(self) -> None:
        with self.assertRaises(captcha.CaptchaError) as ctx:
            captcha.solve(b"not really an image", providers=["local"], timeout=1)
        self.assertIn("no CAPTCHA provider produced an answer", str(ctx.exception))
        self.assertTrue(ctx.exception.detail["attempts"])

    def test_unknown_provider_kind_recorded_not_raised(self) -> None:
        with self.assertRaises(captcha.CaptchaError):
            captcha.solve(b"x", providers=["mystery-box"])

    def test_default_chain_starts_with_the_hf_space(self) -> None:
        chain = captcha.default_providers()
        self.assertTrue(chain[0].startswith("hf:"))
        self.assertIn("local", chain)


class TempmailTest(VaultCase):
    def test_extract_code_prefers_longer_digit_groups(self) -> None:
        self.assertEqual(tempmail.extract_code("Your code is 483920. Expires soon."), "483920")
        self.assertEqual(tempmail.extract_code("PIN: 7291"), "7291")
        self.assertEqual(tempmail.extract_code("token X9K2Q7"), "X9K2Q7")

    def test_extract_code_rejects_year_shaped_noise(self) -> None:
        self.assertIsNone(tempmail.extract_code("Copyright 2024 Acme Corp"))
        self.assertIsNone(tempmail.extract_code(""))

    def test_extract_link(self) -> None:
        self.assertEqual(
            tempmail.extract_link("click https://acme.example/verify?t=abc123. thanks"),
            "https://acme.example/verify?t=abc123",
        )
        self.assertIsNone(tempmail.extract_link("no link here"))

    def test_handle_state_survives_round_trip(self) -> None:
        handle = {"provider": "guerrillamail", "address": "x@guerrillamailblock.com", "token": "t"}
        tempmail._store(self.vault, handle)
        self.assertEqual(tempmail.current(self.vault)["address"], "x@guerrillamailblock.com")
        self.assertTrue(tempmail.state_path(self.vault).is_file())

    def test_unknown_provider_in_handle_fails_cleanly(self) -> None:
        with self.assertRaises(tempmail.MailError):
            tempmail.list_messages({"provider": "nope", "address": "x@y.z"})

    def test_wait_times_out_cleanly_without_a_code(self) -> None:
        # Drives the poll loop. If the network is up this hits the real
        # guerrillamail provider and gets no code; if it is down the provider
        # error is swallowed and the loop still times out clean. Either way the
        # contract is: no exception, found=False.
        handle = {"provider": "guerrillamail", "address": "x@guerrillamailblock.com", "token": "t"}
        started = time.monotonic()
        result = tempmail.wait_for_code(handle, timeout=1, interval=0.05)
        self.assertFalse(result["found"])
        self.assertLess(time.monotonic() - started, 10)


class ResumeTest(VaultCase):
    def test_study_resume_is_explicit(self) -> None:
        state = resume.brief(self.vault)
        self.assertEqual(state["mode"], "study")
        self.assertIn("Study mode", state["next_steps"][0])

    def test_hunter_resume_surfaces_blockers_first(self) -> None:
        self.hunt()
        ledger.append_entry(self.vault, action="login", status="blocked", reason="2fa",
                            human_action_needed="Approve the push on the phone")
        ledger.append_entry(self.vault, action="probe", status="success")
        state = resume.brief(self.vault)
        self.assertTrue(state["next_steps"][0].startswith("BLOCKED login"))
        text = resume.render(state)
        self.assertIn("## Do this next", text)
        self.assertIn("## Blocked", text)
        self.assertIn("login", text)

    def test_resume_warns_about_empty_scope(self) -> None:
        workspace.save_workspace(self.vault, {"mode": "hunter"})
        state = resume.brief(self.vault)
        self.assertTrue(any("Scope is empty" in step for step in state["next_steps"]))

    def test_resume_reports_broken_plugins_and_credentials(self) -> None:
        self.hunt()
        hotplug.ensure_plugins_dir(self.vault)
        (hotplug.plugins_dir(self.vault) / "bad.py").write_text("TOOLS = {", encoding="utf-8")
        credentials.register(self.vault, "token")
        text = resume.render(resume.brief(self.vault))
        self.assertIn("Broken plugins", text)


if __name__ == "__main__":
    unittest.main()
