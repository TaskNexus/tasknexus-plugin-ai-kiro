"""Kiro CLI Provider 测试。

只导入 provider，可脱离宿主运行：在 backend 目录执行
    python -m unittest tasknexus_ai_kiro.tests -v
fixtures/first_turn.jsonl、resume.jsonl、tool_call.jsonl 是 kiro-cli 3.0.0（V3 引擎）的真实 stdout；
fixtures/doc_*.jsonl 按官方文档与 ACP 协议手写，见 fixtures/README.md。
"""

import json
import unittest
from pathlib import Path

from .provider import SERVICE_NAME, TRUST_ALL_FLAG, KiroProvider

FIXTURES = Path(__file__).resolve().parent / "fixtures"
FIRST_SESSION_ID = "sess_4900b929-1697-4985-8013-8ff47173ce03"
TOOL_SESSION_ID = "sess_bd633826-5a43-4024-b6c9-0e19a16b1f46"
TOOL_CALL_ID = "toolu_bdrk_01Wrd4xYLCgo1WhewwT6NAiF"
BASE_ARGV = ["kiro-cli", "chat", "--no-interactive", "--v3", "--output-format", "stream-json"]


def _request(**overrides):
    request = {
        "prompt": "只回复 OK",
        "executable": "kiro-cli",
        "model": "",
        "native_session_id": "",
        "extra_args": [],
        "options": {},
    }
    request.update(overrides)
    return request


def _parse_lines(lines, provider=None, state=None):
    provider = provider or KiroProvider()
    state = state if state is not None else provider.create_parse_state()
    events = []
    for line in lines:
        events.extend(provider.parse_stdout_line(line, state))
    return events, state


def _parse_fixture(name):
    return _parse_lines((FIXTURES / name).read_text(encoding="utf-8").splitlines())


def _of(events, event_type):
    return [event for event in events if event["type"] == event_type]


def _joined(events, event_type):
    return "".join(event["text"] for event in _of(events, event_type))


def _update(update, session_id="sess_test"):
    return json.dumps({"type": "sessionUpdate", "data": {"sessionId": session_id, "update": update}})


def _chunk(text, kind="agent_message_chunk", replay_id="r-1", session_id="sess_test", content_type="text"):
    return _update(
        {"sessionUpdate": kind, "content": {"type": content_type, "text": text}, "_meta": {"kiro": {"replayId": replay_id}}},
        session_id,
    )


class MetadataTests(unittest.TestCase):
    def test_service_name(self):
        self.assertEqual(SERVICE_NAME, "ai.provider.kiro")

    def test_metadata_fields(self):
        metadata = KiroProvider().get_metadata()
        self.assertEqual(metadata["provider"], "kiro")
        self.assertEqual(metadata["display_name"], "Kiro CLI")
        self.assertEqual(metadata["icon"], "icon-[ri--ghost-line]")
        self.assertEqual(metadata["default_executable"], "kiro-cli")
        self.assertTrue(metadata["supports_native_session"])
        self.assertTrue(metadata["supports_model_override"])
        self.assertIn("auto", metadata["suggested_models"])
        self.assertEqual(metadata["secret_env_keys"], ["KIRO_API_KEY"])
        self.assertEqual(
            {field["key"]: field["type"] for field in metadata["credential_fields"]},
            {"KIRO_API_KEY": "secret"},
        )
        fields = {field["key"]: field for field in metadata["option_fields"]}
        self.assertEqual(fields["trust_all_tools"]["type"], "bool")
        self.assertIs(fields["trust_all_tools"]["default"], False)
        self.assertIs(fields["trust_all_tools"]["dangerous"], True)
        self.assertEqual(fields["trust_tools"]["type"], "string")
        self.assertEqual(fields["trust_tools"]["default"], "")

    def test_metadata_is_a_copy(self):
        provider = KiroProvider()
        provider.get_metadata()["option_fields"].clear()
        self.assertEqual(len(provider.get_metadata()["option_fields"]), 2)

    def test_version_command(self):
        self.assertEqual(KiroProvider().build_version_command("/usr/local/bin/kiro-cli"), ["/usr/local/bin/kiro-cli", "--version"])
        self.assertEqual(KiroProvider().build_version_command(""), ["kiro-cli", "--version"])

    def test_option_scope_and_presets(self):
        provider = KiroProvider()
        metadata = provider.get_metadata()
        self.assertEqual(
            {f["key"]: f["scope"] for f in metadata["option_fields"]},
            {"trust_all_tools": "runtime", "trust_tools": "runtime"},
        )
        self.assertEqual(metadata["supported_presets"], {"execution_mode": ["read_only", "workspace_edit", "auto"]})
        self.assertEqual(provider.resolve_presets({"execution_mode": "read_only"}), {"trust_all_tools": False, "trust_tools": ""})
        self.assertEqual(provider.resolve_presets({"execution_mode": "workspace_edit"}), {"trust_all_tools": False})
        self.assertEqual(provider.resolve_presets({"execution_mode": "auto"}), {"trust_all_tools": True})


class BuildCommandTests(unittest.TestCase):
    def test_first_turn_uses_stdin(self):
        command = KiroProvider().build_command(_request())
        self.assertEqual(command["argv"], BASE_ARGV)
        self.assertEqual(command["stdin"], "只回复 OK")

    def test_prompt_never_in_argv(self):
        command = KiroProvider().build_command(_request(prompt="--trust-all-tools 不是参数"))
        self.assertNotIn("--trust-all-tools 不是参数", command["argv"])
        self.assertNotIn(TRUST_ALL_FLAG, command["argv"])
        self.assertEqual(command["stdin"], "--trust-all-tools 不是参数")

    def test_resume_model_options_and_extra_args_order(self):
        command = KiroProvider().build_command(
            _request(
                executable="/usr/local/bin/kiro-cli",
                model="claude-sonnet-5.5",
                native_session_id=FIRST_SESSION_ID,
                extra_args=["--effort", "high"],
                options={"trust_tools": " read_file , grep_search,,"},
            )
        )
        self.assertEqual(
            command["argv"],
            ["/usr/local/bin/kiro-cli"]
            + BASE_ARGV[1:]
            + [
                "--model", "claude-sonnet-5.5",
                "--resume-id", FIRST_SESSION_ID,
                "--trust-tools=read_file,grep_search",
                "--effort", "high",
            ],
        )

    def test_empty_model_and_trust_tools_not_passed(self):
        command = KiroProvider().build_command(_request(model="  ", options={"trust_tools": " , ", "trust_all_tools": False}))
        self.assertEqual(command["argv"], BASE_ARGV)

    def test_dangerous_trust_all_tools_overrides_trust_tools(self):
        command = KiroProvider().build_command(_request(options={"trust_all_tools": True, "trust_tools": "read_file"}))
        self.assertEqual(command["argv"], BASE_ARGV + [TRUST_ALL_FLAG])
        resumed = KiroProvider().build_command(_request(native_session_id="sess_x", options={"trust_all_tools": "true"}))
        self.assertEqual(resumed["argv"][-3:], ["--resume-id", "sess_x", TRUST_ALL_FLAG])

    def test_trust_tools_accepts_mcp_and_patterns(self):
        command = KiroProvider().build_command(_request(options={"trust_tools": "@builtin,@git/status,fs_*"}))
        self.assertEqual(command["argv"][-1], "--trust-tools=@builtin,@git/status,fs_*")

    def test_invalid_options_rejected(self):
        provider = KiroProvider()
        for request in [
            _request(options={"trust_all_tools": "maybe"}),
            _request(options={"trust_all_tools": 2}),
            _request(options={"trust_all_tools": []}),
            _request(options={"trust_tools": ["read_file"]}),
            _request(options={"trust_tools": "read file"}),
            _request(options={"trust_tools": "read_file;rm"}),
            _request(options="trust_all_tools"),
            _request(extra_args="--effort high"),
        ]:
            with self.assertRaises(ValueError, msg=repr(request)):
                provider.build_command(request)

    def test_empty_executable_falls_back_to_default(self):
        command = KiroProvider().build_command(_request(executable=""))
        self.assertEqual(command["argv"][0], "kiro-cli")


class FixtureParseTests(unittest.TestCase):
    def test_recorded_first_turn(self):
        events, state = _parse_fixture("first_turn.jsonl")
        self.assertEqual(_of(events, "session"), [{"type": "session", "native_session_id": FIRST_SESSION_ID}])
        self.assertEqual(state["session_id"], FIRST_SESSION_ID)
        self.assertEqual(_of(events, "delta"), [{"type": "delta", "text": "OK"}])
        self.assertEqual(_of(events, "message"), [{"type": "message", "text": "OK"}])
        self.assertEqual(_of(events, "usage"), [{"type": "usage", "duration_ms": 9843}])
        self.assertEqual(_of(events, "thought"), [])
        self.assertEqual(_of(events, "tool_call"), [])
        self.assertEqual(_of(events, "error"), [])
        self.assertEqual(KiroProvider().finalize(0, "", state), [])

    def test_recorded_resume_keeps_session_and_context(self):
        events, _ = _parse_fixture("resume.jsonl")
        self.assertEqual(_of(events, "session"), [{"type": "session", "native_session_id": FIRST_SESSION_ID}])
        self.assertEqual([event["text"] for event in _of(events, "delta")], ["You asked me to reply with", " exactly: O", "K"])
        self.assertEqual(_of(events, "message"), [{"type": "message", "text": "You asked me to reply with exactly: OK"}])
        self.assertEqual(_of(events, "usage"), [{"type": "usage", "duration_ms": 6855}])
        self.assertEqual(_of(events, "error"), [])

    def test_recorded_tool_call(self):
        events, _ = _parse_fixture("tool_call.jsonl")
        self.assertEqual(_of(events, "session"), [{"type": "session", "native_session_id": TOOL_SESSION_ID}])
        self.assertEqual(
            _of(events, "tool_call"),
            [{
                "type": "tool_call",
                "id": TOOL_CALL_ID,
                "name": "List Directory",
                "input": {"path": ".", "explanation": "List files in the current workspace directory as requested.", "depth": None},
            }],
        )
        self.assertEqual(
            _of(events, "tool_result"),
            [{
                "type": "tool_result",
                "id": TOOL_CALL_ID,
                "output": r"Directory c:\Users\Administrator\.kiro\crew\scratch\e7383503\cli-fixtures\kiro\cwd is empty or does not exist.",
                "is_error": False,
            }],
        )
        # 工具调用之前没有正文，所以 DONE 前面不加分隔符。
        self.assertEqual(_of(events, "delta"), [{"type": "delta", "text": "DONE"}])
        self.assertEqual(_of(events, "message"), [{"type": "message", "text": "DONE"}])
        self.assertEqual(_of(events, "usage"), [{"type": "usage", "duration_ms": 11191}])
        ordered = [event["type"] for event in events if event["type"] in ("tool_call", "tool_result", "delta", "message")]
        self.assertEqual(ordered, ["tool_call", "tool_result", "delta", "message"])

    def test_documented_denied_tool_with_thoughts(self):
        events, state = _parse_fixture("doc_denied_tool.jsonl")
        self.assertEqual(_of(events, "session")[0]["native_session_id"], "sess_00000000-0000-4000-8000-00000000d0c1")
        self.assertEqual(_joined(events, "thought"), "The user wants a file listing; run ls.")
        self.assertEqual(
            _of(events, "tool_call"),
            [{"type": "tool_call", "id": "tooluse_doc_1", "name": "Run command", "input": {"command": "ls -la"}}],
        )
        result = _of(events, "tool_result")[0]
        self.assertTrue(result["is_error"])
        self.assertTrue(result["output"].startswith("[denied] tool permission approval is not supported"))
        # 工具调用之后的新消息与之前的正文用空行分隔。
        self.assertEqual(_joined(events, "delta"), "Listing files now.\n\nI could not run the command.")
        self.assertEqual(_of(events, "message"), [{"type": "message", "text": "I could not run the command."}])
        self.assertEqual(_of(events, "usage"), [{"type": "usage", "duration_ms": 4321}])
        self.assertEqual(_of(events, "error"), [])
        self.assertFalse(state["error_emitted"])

    def test_documented_run_error(self):
        events, state = _parse_fixture("doc_run_error.jsonl")
        self.assertEqual(_of(events, "session")[0]["native_session_id"], "sess_00000000-0000-4000-8000-00000000e441")
        self.assertEqual(
            _of(events, "error"),
            [{"type": "error", "message": "Too many requests, please wait before trying again.（ThrottlingException）"}],
        )
        # 已经从 runError 报过错，非零退出码不再重复报错。
        self.assertEqual(KiroProvider().finalize(1, "[INFO] kas.server.starting {}", state), [])


class LineParseTests(unittest.TestCase):
    def test_unparseable_lines_return_empty(self):
        provider = KiroProvider()
        state = provider.create_parse_state()
        for line in [
            "",
            "   ",
            "not json",
            "\x1b[31mOK\x1b[0m",
            "{broken",
            "[1, 2]",
            "42",
            "null",
            '{"type": "runStarted", "data": {"payloadSchema": "acp", "engine": "v3"}}',
            '{"type": "sessionUpdate", "data": "oops"}',
            '{"type": "sessionUpdate"}',
            '{"type": "unknownRecord", "data": {}}',
        ]:
            self.assertEqual(provider.parse_stdout_line(line, state), [], line)
        self.assertEqual(provider.parse_stdout_line(None, state), [])
        self.assertEqual(state["session_id"], "")

    def test_ignored_updates_only_yield_session(self):
        events, _ = _parse_lines([
            _update({"sessionUpdate": "available_commands_update", "availableCommands": []}),
            _update({"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "prompt echo"}}),
            _update({"sessionUpdate": "plan", "entries": []}),
            _update({"sessionUpdate": "agent_message_chunk", "content": {"type": "image", "data": "..."}}),
            _update({"sessionUpdate": "session_info_update", "_meta": {"kiro": {"kind": "context_usage"}}}),
            _update({"sessionUpdate": "tool_call", "title": "no id"}),
        ])
        self.assertEqual(events, [{"type": "session", "native_session_id": "sess_test"}])

    def test_session_emitted_once_and_from_v2_metadata(self):
        events, _ = _parse_lines([
            json.dumps({"type": "runStarted", "data": {"payloadSchema": "acp", "engine": "v2"}}),
            json.dumps({"type": "metadata", "data": {"sessionId": "d396ce0c-da35-4615-80cf-fdf8ee9cea13"}}),
            _chunk("HEL", session_id="d396ce0c-da35-4615-80cf-fdf8ee9cea13"),
            json.dumps({"type": "runFinished", "data": {"sessionId": "other", "status": "success", "finalText": "HEL"}}),
        ])
        self.assertEqual(_of(events, "session"), [{"type": "session", "native_session_id": "d396ce0c-da35-4615-80cf-fdf8ee9cea13"}])
        self.assertEqual(_joined(events, "delta"), "HEL")

    def test_thinking_content_in_message_chunk_is_thought(self):
        events, _ = _parse_lines([
            _chunk("想一想", content_type="thinking", replay_id="t-1"),
            _chunk("答案", replay_id="r-1"),
            json.dumps({"type": "sessionUpdate", "data": {"sessionId": "sess_test", "update": {
                "sessionUpdate": "agent_message_chunk", "text": "（旧格式）",
            }}}),
        ])
        self.assertEqual(_joined(events, "thought"), "想一想")
        self.assertEqual(_joined(events, "delta"), "答案（旧格式）")

    def test_new_message_id_starts_new_paragraph(self):
        events, _ = _parse_lines([_chunk("第一段", replay_id="a"), _chunk("续", replay_id="a"), _chunk("第二段", replay_id="b")])
        self.assertEqual(_joined(events, "delta"), "第一段续\n\n第二段")

    def test_foreign_session_text_not_mixed_into_reply(self):
        events, _ = _parse_lines([
            _chunk("主回复", session_id="sess_main"),
            _chunk("子 Agent 输出", session_id="sess_child", replay_id="c"),
            _chunk("子 Agent 思考", kind="agent_thought_chunk", session_id="sess_child"),
        ])
        self.assertEqual(_joined(events, "delta"), "主回复")
        self.assertEqual(_of(events, "thought"), [])

    def test_tool_update_without_tool_call_and_raw_output(self):
        events, _ = _parse_lines([
            _update({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "in_progress"}),
            _update({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed", "rawOutput": {"items": [1, 2]}}),
            _update({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed", "rawOutput": "again"}),
        ])
        self.assertEqual(_of(events, "tool_call"), [{"type": "tool_call", "id": "t1", "name": "tool", "input": {}}])
        self.assertEqual(_of(events, "tool_result"), [{"type": "tool_result", "id": "t1", "output": '{"items": [1, 2]}', "is_error": False}])

    def test_tool_name_from_kiro_meta_and_mcp_server(self):
        events, _ = _parse_lines([
            _update({"sessionUpdate": "tool_call", "toolCallId": "m1", "title": "Search docs", "kind": "fetch",
                     "rawInput": {"q": "sdk"}, "_meta": {"kiro": {"serverName": "docs", "toolOrigin": "client"}}}),
            _update({"sessionUpdate": "tool_call", "toolCallId": "b1", "title": "Read", "kind": "read",
                     "_meta": {"kiro": {"toolName": "read_file"}}}),
            _update({"sessionUpdate": "tool_call", "toolCallId": "k1", "kind": "edit", "status": "completed",
                     "content": [{"type": "diff", "path": "/w/a.txt", "oldText": None, "newText": "x"},
                                 {"type": "terminal", "terminalId": "term-1"},
                                 {"type": "content", "content": {"type": "resource_link", "uri": "file:///w/a.txt"}}]}),
        ])
        self.assertEqual([event["name"] for event in _of(events, "tool_call")], ["@docs/Search docs", "read_file", "edit"])
        self.assertEqual(_of(events, "tool_call")[1]["input"], {})
        self.assertEqual(
            _of(events, "tool_result")[0]["output"],
            'diff /w/a.txt\n[terminal term-1]\n{"type": "resource_link", "uri": "file:///w/a.txt"}',
        )

    def test_usage_accumulates_turns(self):
        def info(**kiro):
            return _update({"sessionUpdate": "session_info_update", "_meta": {"kiro": {"kind": "turn_completion", **kiro}}})

        events, _ = _parse_lines([info(elapsedTime=100), info(elapsedTime=250), info()])
        self.assertEqual(_of(events, "usage"), [{"type": "usage", "duration_ms": 100}, {"type": "usage", "duration_ms": 350}])

    def test_run_finished_with_failure_status(self):
        events, state = _parse_lines([
            json.dumps({"type": "runFinished", "data": {"sessionId": "s1", "status": "cancelled", "stopReason": "cancelled", "finalText": ""}}),
        ])
        self.assertEqual(_of(events, "message"), [])
        self.assertEqual(_of(events, "error")[0]["message"], "Kiro CLI 运行未成功结束（status=cancelled，stopReason=cancelled）。")
        self.assertTrue(state["error_emitted"])

    def test_run_error_without_session_or_message(self):
        events, state = _parse_lines([
            json.dumps({"type": "runError", "data": {"sessionId": None, "stage": "session_new"}}),
            json.dumps({"type": "runError", "data": {"sessionId": None, "stage": "session_new"}}),
        ])
        self.assertEqual(events, [{"type": "error", "message": "Kiro CLI 运行失败（stage=session_new）。"}])
        self.assertEqual(state["session_id"], "")

    def test_finished_without_final_text(self):
        events, _ = _parse_lines([json.dumps({"type": "runFinished", "data": {"status": "success", "finalText": None}})])
        self.assertEqual(events, [])


class FinalizeTests(unittest.TestCase):
    def test_success_returns_nothing(self):
        provider = KiroProvider()
        self.assertEqual(provider.finalize(0, "Warning: something", provider.create_parse_state()), [])

    def test_non_zero_exit_drops_log_noise_and_ansi(self):
        provider = KiroProvider()
        stderr = "\n".join([
            "[INFO] kas.server.starting {\"product\":\"KAS\"}",
            "\x1b[31;1merror: unexpected argument '--foo' found\x1b[0m",
            "[ERROR] (node:2840) ExperimentalWarning: SQLite is an experimental feature",
            "(Use `node --trace-warnings ...` to show where the warning was created)",
            "[INFO] fs.workflow.recipes.readDir.ok {}",
        ])
        events = provider.finalize(2, stderr, provider.create_parse_state())
        self.assertEqual(events, [{"type": "error", "message": "error: unexpected argument '--foo' found"}])

    def test_non_zero_exit_keeps_tail_when_only_noise(self):
        provider = KiroProvider()
        events = provider.finalize(1, "x" * 5000 + "\n[INFO] only logs", provider.create_parse_state())
        self.assertEqual(events[0]["type"], "error")
        self.assertLessEqual(len(events[0]["message"]), 2000)
        stderr = "[INFO] kas.server.starting {}"
        self.assertEqual(provider.finalize(1, stderr, provider.create_parse_state())[0]["message"], stderr)

    def test_non_zero_exit_without_stderr(self):
        provider = KiroProvider()
        events = provider.finalize(137, "", provider.create_parse_state())
        self.assertEqual(events[0]["type"], "error")
        self.assertIn("137", events[0]["message"])

    def test_non_zero_exit_after_error_is_silent(self):
        provider = KiroProvider()
        _, state = _parse_lines([json.dumps({"type": "runError", "data": {"message": "boom"}})], provider)
        self.assertEqual(provider.finalize(1, "boom on stderr", state), [])


    def test_dynamic_mcp_rejected_cleanly(self):
        provider = KiroProvider()
        self.assertFalse(provider.get_metadata()["supports_dynamic_mcp"])
        with self.assertRaises(ValueError):
            provider.build_command({"prompt": "hi", "mcp_servers": [{"name": "gat", "url": "http://x"}]})


class ListModelsTests(unittest.TestCase):
    def test_build_list_models_command_and_parse_json_output(self):
        provider = KiroProvider()
        self.assertEqual(
            provider.build_list_models_command(""),
            ["kiro-cli", "chat", "--v3", "--no-interactive", "--list-models", "--format", "json"],
        )
        stdout = json.dumps({
            "models": [
                {"id": "auto", "name": "Auto"},
                {"modelId": "claude-sonnet-4.5"},
                {"id": "auto"},
            ]
        })
        self.assertEqual(provider.parse_models_output(stdout), ["auto", "claude-sonnet-4.5"])

    def test_parse_plain_text_fallback(self):
        stdout = "  auto - Auto\n  claude-opus-4.5 (default)\n"
        self.assertEqual(KiroProvider().parse_models_output(stdout), ["auto", "claude-opus-4.5"])


class AuthTests(unittest.TestCase):
    def test_auth_commands_and_parsers(self):
        provider = KiroProvider()
        self.assertEqual(
            provider.build_auth_login_command(
                "kiro-cli",
                {"license": "pro", "identity_provider": "https://d-123.awsapps.com/start", "region": "us-east-1"},
            ),
            {
                "argv": [
                    "kiro-cli",
                    "login",
                    "--use-device-flow",
                    "--license",
                    "pro",
                    "--identity-provider",
                    "https://d-123.awsapps.com/start",
                    "--region",
                    "us-east-1",
                ],
                "use_pty": True,
                "flow": "device_code",
            },
        )
        self.assertEqual(provider.build_auth_status_command("kiro-cli"), ["kiro-cli", "whoami", "--format", "json"])
        self.assertEqual(provider.build_auth_logout_command("kiro-cli"), ["kiro-cli", "logout"])
        parsed = provider.parse_auth_output("Open https://device.sso.us-east-1.amazonaws.com/ and enter code ABCD-EFGH")
        self.assertEqual(parsed["auth_url"], "https://device.sso.us-east-1.amazonaws.com/")
        self.assertEqual(parsed["user_code"], "ABCD-EFGH")
        status = provider.parse_auth_status(0, json.dumps({"email": "kiro@example.com"}), "")
        self.assertTrue(status["logged_in"])
        self.assertEqual(status["account"], "kiro@example.com")


class ModuleProviderTests(unittest.TestCase):
    def test_set_module_version_and_after_save(self):
        import importlib
        import sys
        import types
        from unittest import mock

        stored = {}

        class FakeRecord:
            def __init__(self, config):
                self.config = config

        class FakeManager:
            def filter(self, plugin_id):
                record = FakeRecord(dict(stored[plugin_id])) if plugin_id in stored else None
                return mock.Mock(first=lambda: record)

            def update_or_create(self, plugin_id, defaults):
                stored[plugin_id] = dict(defaults["config"])
                return FakeRecord(dict(stored[plugin_id])), True

        fake_models = types.ModuleType("plugin_system.models")
        fake_models.PluginGlobalConfig = types.SimpleNamespace(objects=FakeManager())
        fake_modules = mock.Mock()
        fake_modules.list_agents.return_value = [
            {"id": 1, "status": "ONLINE", "features": ["ai"]},
            {"id": 2, "status": "OFFLINE", "features": ["ai"]},
        ]
        fake_services = types.ModuleType("plugin_system.sdk.services")
        fake_services.get_service = lambda name: fake_modules if name == "client_agent.modules" else None

        patches = {
            "plugin_system.models": fake_models,
            "plugin_system.sdk.services": fake_services,
        }
        stubbed_base = "plugin_system.base" not in sys.modules
        if stubbed_base:
            class FakeHandler:
                def normalize_config(self, value):
                    return dict(value)

            fake_base = types.ModuleType("plugin_system.base")
            fake_base.PluginGlobalConfigHandler = FakeHandler
            fake_base.TaskNexusPlugin = object
            patches["plugin_system"] = types.ModuleType("plugin_system")
            patches["plugin_system.base"] = fake_base
            patches["plugin_system.sdk"] = types.ModuleType("plugin_system.sdk")

        module_name = f"{__package__}.plugin"
        try:
            with mock.patch.dict(sys.modules, patches):
                plugin_module = importlib.import_module(module_name)
                provider = plugin_module.KiroModuleProvider()
                self.assertEqual(provider.set_module_version(plugin_module.MODULE_ID, "1.2.3"), "1.2.3")
                self.assertEqual(stored[plugin_module.PLUGIN_ID], {"cli_version": "1.2.3"})
                self.assertEqual(plugin_module.load_cli_version(), "1.2.3")
                fake_modules.list_agents.assert_called_once_with(feature="ai")
                fake_modules.trigger_sync.assert_called_once_with(1)

                fake_modules.trigger_sync.reset_mock()
                self.assertEqual(provider.set_module_version(plugin_module.MODULE_ID, ""), "")
                self.assertEqual(stored[plugin_module.PLUGIN_ID], {"cli_version": ""})
                fake_modules.trigger_sync.assert_called_once_with(1)

                with self.assertRaises(ValueError):
                    provider.set_module_version("ai.unknown", "1.2.3")
                with self.assertRaises(ValueError):
                    provider.set_module_version(plugin_module.MODULE_ID, "bad version!")
        finally:
            if stubbed_base:
                sys.modules.pop(module_name, None)


if __name__ == "__main__":
    unittest.main()
