# Kiro CLI 输出录制

## 真实输出（kiro-cli 3.0.0，V3 引擎，KAS 0.66.70）

在 Windows 开发机上以空目录为 cwd、prompt 通过 stdin 传入、`NO_COLOR=1`、`TERM=dumb`、默认模型（`auto`）、不带任何信任选项录制，原样保存 stdout：

| 文件 | 命令 | stdin |
| :-- | :-- | :-- |
| `first_turn.jsonl` | `kiro-cli chat --no-interactive --output-format stream-json` | `Reply with exactly: OK` |
| `resume.jsonl` | 同上 + `--resume-id sess_4900b929-1697-4985-8013-8ff47173ce03` | `What exact text did I ask you to reply with last time? Answer in under 8 words.` |
| `tool_call.jsonl` | 同 `first_turn.jsonl`（新会话） | `Use a tool to list the files in the current directory, then reply DONE.` |

三次运行退出码均为 0。stderr 不是 JSON，内容是 KAS 启动日志（`[INFO] ...`）、Node 的 `ExperimentalWarning: SQLite ...` 和 Windows 管理员身份警告，未保存。

这三份输出确认了：

- 录制时命令行没有写 `--v3`，开发机的全局设置 `chat.agentEngine = "v3"` 让运行走了 V3（`runStarted.data.engine == "v3"`）。Runner 的 HOME 是空白的，没有这个设置，所以插件显式传 `--v3`，输出格式与这里一致。
- 会话 ID 是 `sess_<uuid>`，每条 `sessionUpdate` 和 `runFinished` 的 `data.sessionId` 都带着它；`--resume-id <sess_...>` 续聊后会话 ID 不变，模型记得上一轮内容。
- 正文是 `agent_message_chunk`（`content.text`，逐段增量），`runFinished.data.finalText` 是最后一段回答。
- 工具调用：`tool_call`（`toolCallId`、`title`、`kind`、`rawInput`）→ `tool_call_update`（`in_progress`）→ `tool_call_update`（`completed`，`content[].content.text` 与 `rawOutput`）。只读的目录列举工具在不带信任选项时可以直接运行。
- 用量：Kiro 不输出 token 数，只有 `session_info_update` 里 `kind=turn_completion` 的 `elapsedTime`（毫秒）和以 credit 计的 `promptTurnSummaries[].usage`。
- `available_commands_update`、`config_option_update`、`context_usage`、`focus_update`、`hook_update` 等记录与对话内容无关，解析时忽略。录制机上的全局 Hook（`orca-agent-status`）和 Kiro Crew 的 agent 列表出现在这些记录里，属于开发机环境，不影响解析。

脱敏：检查过密钥、邮箱、账户 ID、Profile ARN、URL，没有发现；文件未做修改。保留的本机路径（cwd、Hook 文件路径）不含敏感信息。

## 来自文档（需在 Runner 中重新录制）

以下文件**不是真实输出**，按 [Kiro CLI headless 文档](https://kiro.dev/docs/cli/headless/)和 ACP `session/update` 的结构手写，字段形状与上面的真实输出保持一致：

| 文件 | 覆盖内容 | 依据 |
| :-- | :-- | :-- |
| `doc_denied_tool.jsonl` | `agent_thought_chunk` 思考增量；需要确认的命令工具在非交互模式下被拒绝（`tool_call_update` `status=failed`）；工具之后的第二段正文 | 文档给出的拒绝信息 `[denied] tool permission approval is not supported in non-interactive mode. Use --trust-all-tools to auto-approve.`；ACP 的 `agent_thought_chunk` / `tool_call_update.status` |
| `doc_run_error.jsonl` | V3 运行失败时的终止记录 `runError`（`sessionId`、`stage`、`message`、`errorType`、`retryErrorType`） | 文档的 `runError` 字段说明（文档标注为 3.5.0 起；3.0.0 是否输出未验证） |

在 Runner 中登录后，应以「运行 `ls` 列出当前目录」（不带信任选项，触发拒绝）和一个不存在的 `--model`（触发 `runError`）重新录制并替换它们。
