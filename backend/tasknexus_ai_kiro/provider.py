"""Kiro CLI 适配器（只依赖标准库，契约见底座 docs/RUNTIME_CONTRACT.md 第 1 节）。

实测版本：kiro-cli 3.0.0（V3 引擎，KAS 0.66.70）。

命令：
    kiro-cli chat --no-interactive --v3 --output-format stream-json
             [--model <m>] [--resume-id <session_id>] [--trust-all-tools | --trust-tools=<ids>] [extra_args...]

prompt 通过 stdin 传入（``--no-interactive`` 且没有位置参数时读取整个 stdin，已实测）。
``--output-format stream-json`` 每行输出一个 JSON 记录：``runStarted``、``sessionUpdate``（ACP 的
``session/update`` 通知）、``runFinished``，V3 失败时以 ``runError`` 结束。
``--v3`` 必须显式传入：没有指定引擎的 headless 运行默认走 V2（实测机器上全局设置了
``chat.agentEngine = "v3"``，Runner 的空白 HOME 没有这个设置）。
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

PROVIDER_KEY = "kiro"
SERVICE_NAME = f"ai.provider.{PROVIDER_KEY}"
DISPLAY_NAME = "Kiro CLI"
DEFAULT_EXECUTABLE = "kiro-cli"
STDERR_TAIL_CHARS = 2000

TRUST_ALL_FLAG = "--trust-all-tools"
TRUST_TOOLS_FLAG = "--trust-tools"
TERMINAL_TOOL_STATUSES = ("completed", "failed")
THINKING_CONTENT_TYPES = ("thinking", "reasoning")

_TOOL_ID_PATTERN = re.compile(r"^[A-Za-z0-9_@*?./:\-]+$")
_TRUE_STRINGS = ("1", "true", "yes", "on")
_FALSE_STRINGS = ("", "0", "false", "no", "off")
_ANSI_PATTERN = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_HTTPS_URL_PATTERN = re.compile(r"https://[^\s<>\"'`\x00-\x1f]+")
_DEVICE_CODE_PATTERN = re.compile(r"\b([A-Z0-9]{4,5}-[A-Z0-9]{4,5})\b")
# Kiro CLI 的 stderr 混有大量 KAS 启动日志和 Node 的实验特性警告，报错时去掉这些噪音。
_STDERR_NOISE_PATTERNS = (
    re.compile(r"^\[(?:INFO|DEBUG|TRACE)\]\s"),
    re.compile(r"ExperimentalWarning:"),
    re.compile(r"^\(Use `node --trace-warnings"),
)

_METADATA: dict[str, Any] = {
    "provider": PROVIDER_KEY,
    "display_name": DISPLAY_NAME,
    "icon": "icon-[ri--ghost-line]",
    "default_executable": DEFAULT_EXECUTABLE,
    "supports_native_session": True,
    "supports_model_override": True,
    "supports_dynamic_mcp": False,
    "supported_presets": {
        "execution_mode": ["read_only", "workspace_edit", "auto"],
    },
    "suggested_models": ["auto", "claude-sonnet-5.5", "claude-opus-5.5", "claude-haiku-5.5"],
    "credential_fields": [
        {
            "key": "KIRO_API_KEY",
            "label": "API Key",
            "type": "secret",
            "placeholder": "kiro_...",
            "description": "留空则使用 Runner HOME 中的 CLI 登录态。",
        },
    ],
    "secret_env_keys": ["KIRO_API_KEY"],
    "auth": {
        "modes": ["browser_oauth", "api_key"],
        "default_mode": "browser_oauth",
        "browser_login": {
            "supported": True,
            "flow": "device_code",
            "label": "Kiro 设备码浏览器登录",
            "description": "在 Runner 容器中运行 kiro-cli login --use-device-flow，在浏览器中打开验证链接并输入设备码完成登录。",
            "input_placeholder": "",
            "supports_status": True,
            "supports_logout": True,
            "options": [
                {
                    "key": "license",
                    "label": "账号许可类型",
                    "type": "select",
                    "default": "free",
                    "choices": [
                        {"value": "free", "label": "免费账号（Builder ID / Google / GitHub）"},
                        {"value": "pro", "label": "企业账号（IAM Identity Center）"},
                    ],
                    "description": "对应 --license 参数。",
                },
                {
                    "key": "identity_provider",
                    "label": "Identity Provider URL（企业版选填）",
                    "type": "text",
                    "default": "",
                    "placeholder": "https://<start-url>.awsapps.com/start",
                    "description": "选择企业账号（pro）时填写。",
                },
                {
                    "key": "region",
                    "label": "AWS 区域（企业版选填）",
                    "type": "text",
                    "default": "",
                    "placeholder": "us-east-1",
                    "description": "选择企业账号（pro）时填写。",
                },
            ],
        },
    },
    "option_fields": [
        {
            "key": "trust_all_tools",
            "label": "信任所有工具",
            "type": "bool",
            "scope": "runtime",
            "default": False,
            "dangerous": True,
            "description": (
                "对应 --trust-all-tools：模型可以不经确认执行任意命令、修改任意文件，Hook 的确认请求也会被自动批准。"
                "开启后「信任的工具」不再生效。非交互模式无法弹出确认，不开启时需要确认的工具（如执行命令、写文件）会被直接拒绝。"
                "只应在隔离的 Runner 中使用。"
            ),
        },
        {
            "key": "trust_tools",
            "label": "信任的工具",
            "type": "string",
            "scope": "runtime",
            "default": "",
            # 信任 run_command / write 这类工具等于放开执行命令和写文件，非空即视为危险
            "dangerous": True,
            "description": (
                "对应 --trust-tools=<逗号分隔的工具 ID>，例如 read_file,grep_search；留空时不传该参数（只有默认允许的只读工具可用）。"
                "信任执行命令或写文件类工具（如 run_command、execute_pwsh、write）等同于放开对应能力，请只填需要的工具。"
            ),
        },
    ],
}


def _tail(text: str, limit: int = STDERR_TAIL_CHARS) -> str:
    stripped = str(text or "").strip()
    if len(stripped) <= limit:
        return stripped
    return stripped[-limit:]


def _strip_ansi(text: str) -> str:
    return _ANSI_PATTERN.sub("", str(text or ""))


def _clean_stderr(text: str) -> str:
    plain = _strip_ansi(text)
    kept = [
        line
        for line in plain.splitlines()
        if line.strip() and not any(pattern.search(line) for pattern in _STDERR_NOISE_PATTERNS)
    ]
    cleaned = _tail("\n".join(kept))
    return cleaned or _tail(plain)


def _string_list(value: Any, field_name: str) -> list[str]:
    if value in (None, ""):
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{field_name} 必须是字符串列表。")
    return [str(item) for item in value]


def _option_bool(value: Any, field_name: str) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in _TRUE_STRINGS:
            return True
        if lowered in _FALSE_STRINGS:
            return False
    raise ValueError(f"{field_name} 必须是布尔值。")


def _trust_tools(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("trust_tools 必须是逗号分隔的工具 ID 字符串。")
    tools = [item.strip() for item in value.split(",") if item.strip()]
    for tool in tools:
        if not _TOOL_ID_PATTERN.match(tool):
            raise ValueError(f"trust_tools 中的工具 ID 不合法：{tool}")
    return ",".join(tools)


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return None


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _kiro_meta(update: dict) -> dict:
    meta = update.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    return kiro if isinstance(kiro, dict) else {}


class KiroProvider:
    """无状态 Provider，解析状态保存在 ``create_parse_state()`` 返回的 dict 中。"""

    def get_metadata(self) -> dict:
        return copy.deepcopy(_METADATA)

    def resolve_presets(self, presets: dict) -> dict:
        resolved: dict[str, Any] = {}
        execution_mode = str(presets.get("execution_mode") or "").strip()
        if execution_mode == "read_only":
            resolved["trust_all_tools"] = False
            resolved["trust_tools"] = ""
        elif execution_mode == "workspace_edit":
            resolved["trust_all_tools"] = False
        elif execution_mode == "auto":
            resolved["trust_all_tools"] = True
        return resolved

    def create_parse_state(self) -> dict:
        return {
            "session_id": "",
            "error_emitted": False,
            "emitted_errors": [],
            "last_error_hint": "",
            "started_tool_ids": [],
            "finished_tool_ids": [],
            "tool_names": {},
            "text_emitted": False,
            "last_text_key": "",
            "tool_since_text": False,
            "thought_emitted": False,
            "last_thought_key": "",
            "tool_since_thought": False,
            "duration_ms": 0,
        }

    def build_version_command(self, executable: str) -> list[str]:
        return [str(executable or DEFAULT_EXECUTABLE), "--version"]

    def build_auth_login_command(self, executable: str, login_options: dict | None = None) -> dict:
        options = login_options if isinstance(login_options, dict) else {}
        license_type = str(options.get("license") or "free").strip()
        if license_type not in ("free", "pro"):
            raise ValueError(f"不支持的 Kiro 许可类型：{license_type}")
        argv = [str(executable or DEFAULT_EXECUTABLE), "login", "--use-device-flow", "--license", license_type]
        if license_type == "pro":
            idp = str(options.get("identity_provider") or "").strip()
            region = str(options.get("region") or "").strip()
            if idp:
                if not idp.startswith("https://") or any(ch in idp for ch in "\r\n\x00 "):
                    raise ValueError("Identity Provider URL 必须是合法的 https:// 地址。")
                argv += ["--identity-provider", idp]
            if region:
                if not re.match(r"^[a-z0-9-]+$", region):
                    raise ValueError(f"AWS 区域格式不合法：{region}")
                argv += ["--region", region]
        return {"argv": argv, "use_pty": True, "flow": "device_code"}

    def parse_auth_output(self, output: str) -> dict:
        cleaned = _strip_ansi(output)
        auth_url = ""
        for match in _HTTPS_URL_PATTERN.finditer(cleaned):
            auth_url = match.group(0).rstrip(".,;:!?)]}'\"")
            break
        code_match = _DEVICE_CODE_PATTERN.search(cleaned)
        return {
            "auth_url": auth_url,
            "user_code": code_match.group(1) if code_match else "",
            "needs_input": False,
            "input_prompt": "",
            "hint": "打开设备验证链接并输入一次性验证码完成授权，完成后将自动结束。",
        }

    def build_auth_status_command(self, executable: str) -> list[str]:
        return [str(executable or DEFAULT_EXECUTABLE), "whoami", "--format", "json"]

    def parse_auth_status(self, return_code: int, stdout: str, stderr: str) -> dict:
        cleaned = _strip_ansi(stdout).strip()
        try:
            payload = json.loads(cleaned) if cleaned else {}
        except ValueError:
            payload = {}
        if return_code == 0 and isinstance(payload, dict) and payload:
            account = str(
                payload.get("email")
                or payload.get("username")
                or payload.get("account")
                or payload.get("profile")
                or ""
            ).strip()
            return {
                "logged_in": True,
                "auth_method": "browser_oauth",
                "account": account,
                "detail": str(payload.get("provider") or payload.get("region") or ""),
                "error": "",
            }
        detail = _clean_stderr(f"{stdout or ''}\n{stderr or ''}")
        return {
            "logged_in": return_code == 0,
            "auth_method": "browser_oauth" if return_code == 0 else "none",
            "account": "",
            "detail": detail[:300],
            "error": "",
        }

    def build_auth_logout_command(self, executable: str) -> list[str]:
        return [str(executable or DEFAULT_EXECUTABLE), "logout"]

    def build_list_models_command(self, executable: str) -> list[str]:
        return [
            str(executable or DEFAULT_EXECUTABLE),
            "chat",
            "--v3",
            "--no-interactive",
            "--list-models",
            "--format",
            "json",
        ]

    def parse_models_output(self, stdout: str, stderr: str = "") -> list[str]:
        cleaned = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", stdout or "").strip()
        if not cleaned:
            return []
        try:
            payload = json.loads(cleaned)
        except ValueError:
            models: list[str] = []
            for raw_line in cleaned.splitlines():
                line = raw_line.strip().lstrip("-* ").strip()
                match = re.match(r"^`?([A-Za-z0-9][A-Za-z0-9._:/-]{0,127})`?(?:\s|$|\()", line)
                if match and match.group(1).lower() not in {"available", "models", "model", "name"}:
                    models.append(match.group(1))
            return list(dict.fromkeys(models))
        items = payload.get("models") if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            return []
        models = []
        for item in items:
            if isinstance(item, str) and item.strip():
                models.append(item.strip())
            elif isinstance(item, dict):
                model_id = str(item.get("id") or item.get("modelId") or item.get("model_id") or item.get("name") or "").strip()
                if model_id:
                    models.append(model_id)
        return list(dict.fromkeys(models))

    def build_command(self, request: dict) -> dict:
        prompt = str(request.get("prompt") or "")
        executable = str(request.get("executable") or "").strip() or DEFAULT_EXECUTABLE
        model = str(request.get("model") or "").strip()
        session_id = str(request.get("native_session_id") or "").strip()
        extra_args = _string_list(request.get("extra_args"), "extra_args")
        options = request.get("options") or {}
        if not isinstance(options, dict):
            raise ValueError("options 必须是对象。")

        trust_all = _option_bool(options.get("trust_all_tools"), "trust_all_tools")
        trust_tools = _trust_tools(options.get("trust_tools"))

        if request.get("mcp_servers"):
            raise ValueError(f"{DISPLAY_NAME} 暂不支持按次动态挂载 MCP 服务。")
        argv = [executable, "chat", "--no-interactive", "--v3", "--output-format", "stream-json"]
        if model:
            argv += ["--model", model]
        if session_id:
            argv += ["--resume-id", session_id]
        if trust_all:
            argv.append(TRUST_ALL_FLAG)
        elif trust_tools:
            argv.append(f"{TRUST_TOOLS_FLAG}={trust_tools}")
        argv += extra_args
        return {"argv": argv, "stdin": prompt}

    # ------------------------------------------------------------------ parse

    def parse_stdout_line(self, line: str, state: dict) -> list[dict]:
        try:
            text = str(line or "").strip()
            if not text:
                return []
            payload = json.loads(text)
        except (TypeError, ValueError):
            return []
        if not isinstance(payload, dict):
            return []
        try:
            return self._dispatch(payload, state)
        except Exception:  # noqa: BLE001 - 契约要求无法解析的行返回 []
            return []

    def finalize(self, return_code: int, stderr_text: str, state: dict) -> list[dict]:
        if return_code == 0 or state.get("error_emitted"):
            return []
        message = (
            _clean_stderr(stderr_text)
            or str(state.get("last_error_hint") or "").strip()
            or f"{DISPLAY_NAME} 进程异常退出（退出码 {return_code}）。"
        )
        state["error_emitted"] = True
        return [{"type": "error", "message": message}]

    # --------------------------------------------------------------- helpers

    def _dispatch(self, payload: dict, state: dict) -> list[dict]:
        record_type = payload.get("type")
        data = payload.get("data")
        if not isinstance(data, dict):
            return []
        session_id = str(data.get("sessionId") or "").strip()
        main_session = state.get("session_id") or ""
        events = self._session_event(session_id, state)
        if record_type == "sessionUpdate":
            update = data.get("update")
            if not isinstance(update, dict):
                return events
            # 子会话（如子 Agent）的正文不混入主回复。
            foreign = bool(main_session and session_id and session_id != main_session)
            return events + self._handle_update(update, state, foreign)
        if record_type == "runFinished":
            return events + self._handle_run_finished(data, state)
        if record_type == "runError":
            return events + self._handle_run_error(data, state)
        return events

    @staticmethod
    def _session_event(session_id: str, state: dict) -> list[dict]:
        if not session_id or state.get("session_id"):
            return []
        state["session_id"] = session_id
        return [{"type": "session", "native_session_id": session_id}]

    @staticmethod
    def _error_event(message: str, state: dict) -> list[dict]:
        emitted = state.setdefault("emitted_errors", [])
        state["last_error_hint"] = message
        if message in emitted:
            return []
        emitted.append(message)
        state["error_emitted"] = True
        return [{"type": "error", "message": message}]

    def _handle_update(self, update: dict, state: dict, foreign: bool) -> list[dict]:
        kind = update.get("sessionUpdate")
        if kind in ("agent_message_chunk", "agent_thought_chunk"):
            if foreign:
                return []
            return self._handle_chunk(update, state, thinking=kind == "agent_thought_chunk")
        if kind in ("tool_call", "tool_call_update"):
            return self._handle_tool(update, state)
        if kind == "session_info_update":
            return self._handle_session_info(update, state, foreign)
        return []

    @staticmethod
    def _chunk_key(update: dict) -> str:
        message_id = update.get("messageId")
        if isinstance(message_id, str) and message_id:
            return message_id
        replay_id = _kiro_meta(update).get("replayId")
        return replay_id if isinstance(replay_id, str) else ""

    def _handle_chunk(self, update: dict, state: dict, thinking: bool) -> list[dict]:
        content = update.get("content")
        content = content if isinstance(content, dict) else {}
        text = content.get("text")
        if text is None:
            text = update.get("text")
        if not isinstance(text, str) or not text:
            return []
        if content.get("type") in THINKING_CONTENT_TYPES:
            thinking = True
        prefix = "thought" if thinking else "text"
        key = self._chunk_key(update)
        last_key = state.get(f"last_{prefix}_key") or ""
        separate = bool(state.get(f"{prefix}_emitted")) and (
            bool(state.get(f"tool_since_{prefix}")) or bool(key and last_key and key != last_key)
        )
        state[f"{prefix}_emitted"] = True
        state[f"tool_since_{prefix}"] = False
        if key:
            state[f"last_{prefix}_key"] = key
        if separate:
            text = "\n\n" + text
        return [{"type": "thought" if thinking else "delta", "text": text}]

    def _handle_tool(self, update: dict, state: dict) -> list[dict]:
        tool_id = str(update.get("toolCallId") or "")
        if not tool_id:
            return []
        state["tool_since_text"] = True
        state["tool_since_thought"] = True
        names = state.setdefault("tool_names", {})
        name = self._tool_name(update)
        if name and tool_id not in names:
            names[tool_id] = name

        events: list[dict] = []
        started = state.setdefault("started_tool_ids", [])
        if tool_id not in started:
            started.append(tool_id)
            raw_input = update.get("rawInput")
            events.append(
                {
                    "type": "tool_call",
                    "id": tool_id,
                    "name": names.get(tool_id) or "tool",
                    "input": raw_input if raw_input is not None else {},
                }
            )
        status = str(update.get("status") or "")
        finished = state.setdefault("finished_tool_ids", [])
        if status in TERMINAL_TOOL_STATUSES and tool_id not in finished:
            finished.append(tool_id)
            events.append(
                {
                    "type": "tool_result",
                    "id": tool_id,
                    "output": self._tool_output(update),
                    "is_error": status == "failed",
                }
            )
        return events

    @staticmethod
    def _tool_name(update: dict) -> str:
        kiro = _kiro_meta(update)
        name = ""
        for key in ("toolName", "toolId"):
            value = kiro.get(key)
            if isinstance(value, str) and value.strip():
                name = value.strip()
                break
        if not name:
            for key in ("title", "kind"):
                value = update.get(key)
                if isinstance(value, str) and value.strip():
                    name = value.strip()
                    break
        server = kiro.get("serverName") or kiro.get("mcpServerName")
        if name and isinstance(server, str) and server.strip():
            return f"@{server.strip()}/{name}"
        return name

    @staticmethod
    def _tool_output(update: dict) -> str:
        parts: list[str] = []
        content = update.get("content")
        if isinstance(content, list):
            for item in content:
                if not isinstance(item, dict):
                    continue
                item_type = item.get("type")
                if item_type == "content":
                    block = item.get("content")
                    if isinstance(block, dict) and block.get("type") == "text":
                        parts.append(str(block.get("text") or ""))
                    elif block is not None:
                        parts.append(_dumps(block))
                elif item_type == "diff":
                    parts.append(f"diff {item.get('path') or ''}".strip())
                elif item_type == "terminal":
                    parts.append(f"[terminal {item.get('terminalId') or ''}]")
        if parts:
            return "\n".join(parts)
        raw_output = update.get("rawOutput")
        if raw_output is None:
            return ""
        if isinstance(raw_output, str):
            return raw_output
        return _dumps(raw_output)

    @staticmethod
    def _handle_session_info(update: dict, state: dict, foreign: bool) -> list[dict]:
        kiro = _kiro_meta(update)
        if foreign or kiro.get("kind") != "turn_completion":
            return []
        elapsed = _int_or_none(kiro.get("elapsedTime"))
        if elapsed is None:
            return []
        # 一次运行可能有多个 turn（如工作流），duration_ms 取累计值；Kiro 不输出 token 数。
        state["duration_ms"] = int(state.get("duration_ms") or 0) + elapsed
        return [{"type": "usage", "duration_ms": state["duration_ms"]}]

    def _handle_run_finished(self, data: dict, state: dict) -> list[dict]:
        status = str(data.get("status") or "")
        if status and status != "success":
            detail = data.get("message") or data.get("error")
            if isinstance(detail, str) and detail.strip():
                message = detail.strip()
            else:
                stop_reason = str(data.get("stopReason") or "")
                message = f"{DISPLAY_NAME} 运行未成功结束（status={status}" + (
                    f"，stopReason={stop_reason}）。" if stop_reason else "）。"
                )
            return self._error_event(message, state)
        final_text = data.get("finalText")
        if isinstance(final_text, str) and final_text:
            return [{"type": "message", "text": final_text}]
        return []

    def _handle_run_error(self, data: dict, state: dict) -> list[dict]:
        message = str(data.get("message") or "").strip()
        error_type = str(data.get("errorType") or "").strip()
        if not message:
            stage = str(data.get("stage") or "").strip()
            message = f"{DISPLAY_NAME} 运行失败" + (f"（stage={stage}）。" if stage else "。")
        if error_type:
            message = f"{message}（{error_type}）"
        return self._error_event(message, state)
