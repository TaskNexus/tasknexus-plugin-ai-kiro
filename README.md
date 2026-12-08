# tasknexus-plugin-ai-kiro

TaskNexus AI 底座插件（`ai` 2.x）的 Kiro CLI 厂商插件。纯后端，没有前端工程，也没有数据库迁移。

- 插件 ID：`ai_kiro`
- 服务名：`ai.provider.kiro`（底座通过 `list_services("ai.provider.")` 发现）
- 契约：底座仓库 `docs/RUNTIME_CONTRACT.md` 第 1 节
- 实测版本：kiro-cli 3.0.0（V3 引擎）
- 图标：`icon-[ri--robot-2-line]`（Remix 图标里没有 Kiro 图标，前端兜底类）

本插件只负责把一次运行请求翻译成命令行、把 CLI 的 stdout 翻译成底座事件；进程的启动、`cwd`、`HOME`、环境变量、超时与取消都由底座 / Runner 处理。

## 命令

```text
kiro-cli chat --no-interactive --v3 --output-format stream-json \
         [--model <模型>] [--resume-id <会话 ID>] [--trust-all-tools | --trust-tools=<工具 ID 列表>] [全局 extra_args...]
```

- prompt 通过 **stdin** 传入：`--no-interactive` 且没有位置参数时，Kiro 把整个 stdin 当作指令（已实测）。因此以 `-` 开头的 prompt 和超长 prompt 都安全。`extra_args` 里不要放位置参数，否则 Kiro 不再读取 stdin。
- `--v3` 必须显式传入。官方文档说明没有指定引擎的 headless 运行默认走 V2；实测机器上能走 V3 是因为全局设置了 `chat.agentEngine = "v3"`，Runner 的空白 HOME 没有这个设置。V2 与 V3 的 `--trust-tools` 工具名不同，会话 ID 格式也不同。
- `--output-format stream-json` 每行输出一个 JSON 记录（ACP 事件），不含 ANSI 控制符。
- `--model` 只在请求带模型时传入，可选值见 `kiro-cli chat --list-models`（`auto` 为默认）。
- 版本检测：`kiro-cli --version`（输出 `kiro-cli 3.0.0`）。

事件映射：

| CLI 输出 | 底座事件 |
| :-- | :-- |
| 任意记录 `data.sessionId` 第一次出现（V2 为 `metadata` 记录） | `session` |
| `sessionUpdate` → `agent_message_chunk` 的 `content.text` | `delta` |
| `sessionUpdate` → `agent_thought_chunk`（或 `content.type` 为 `thinking` / `reasoning` 的消息块） | `thought` |
| `sessionUpdate` → `tool_call`（没有 `tool_call` 时第一条 `tool_call_update`） | `tool_call`（`name` 取 `_meta.kiro.toolName`，没有时取 `title` / `kind`；MCP 工具写作 `@<server>/<name>`） |
| `tool_call_update` 的 `status=completed` / `failed` | `tool_result`（`content` 中的文本，没有时取 `rawOutput`；`failed` 为错误） |
| `sessionUpdate` → `session_info_update`，`_meta.kiro.kind=turn_completion` | `usage`（只有 `duration_ms`，多个 turn 累加） |
| `runFinished` 的 `finalText` | `message`（最后一段回答） |
| `runFinished` 的 `status` 不是 `success` | `error` |
| `runError`（V3 失败的终止记录） | `error`（`message`，带 `errorType` 时附在后面） |

- 工具调用之后或消息 ID（`messageId` / `_meta.kiro.replayId`）变化时，新一段正文前加一个空行。
- `data.sessionId` 与主会话不同的正文和思考（子会话）不混入主回复。
- Kiro 不输出 token 数，只有以 credit 计的消耗（`promptTurnSummaries[].usage`），契约的 `usage` 没有对应字段，因此只报告 `duration_ms`。
- 非零退出码且没有产生过 `error` 时，`finalize` 去掉 stderr 里的 ANSI 控制符、`[INFO]` / `[DEBUG]` 日志行和 Node 的 `ExperimentalWarning`，取剩余内容的末尾作为错误信息。退出码含义：1 一般失败（含未登录、参数错误），3 `--require-mcp-startup` 时 MCP 启动失败，4 指定的 agent 或 mode 不可用。

## 续聊

`supports_native_session = true`。首轮从 `data.sessionId` 取会话 ID（`sess_<uuid>`），续聊时传 `--resume-id <会话 ID>`（已实测：续聊后会话 ID 不变，模型记得上一轮内容）。不使用只能“续最近一次”的 `--resume`，并发时会串会话。

Kiro 按目录把会话保存在 `HOME` 下的本地数据库里（`~/.kiro/`、`~/.local/share/kiro-cli/`），所以续聊必须使用首轮相同的工作目录和 `HOME`；底座在首轮后锁定二者。Kiro CLI 3.6 起，续聊一个正在别处打开的本地会话会直接退出并给出提示，底座同一会话同时只允许一个运行，不受影响。

## 选项与危险选项

| 选项 | 类型 | 默认 | 说明 |
| :-- | :-- | :-- | :-- |
| `trust_all_tools` | bool | `false` | 对应 `--trust-all-tools` |
| `trust_tools` | string | `""` | 对应 `--trust-tools=<逗号分隔的工具 ID>`，留空时不传 |

- 不开启任何信任时，只读工具（如列目录、读文件）可以直接运行；需要确认的工具（执行命令、写文件等）在非交互模式下被拒绝，工具结果为 `[denied] tool permission approval is not supported in non-interactive mode...`。
- `trust_all_tools=true`：**危险**。模型不经确认执行任意命令、修改任意文件，Hook 的确认请求也会被自动批准。开启后 `trust_tools` 不再生效。
- `trust_tools`：例如 `read_file,grep_search`。工具 ID 只能包含字母、数字和 `_ @ * ? . / : -`，否则视为非法选项。信任 `run_command`、`execute_pwsh`、`write` 这类工具等同于放开对应能力，请只填需要的工具。

危险值只能在全局配置中设置，项目级无法设置任何选项。`extra_args` 同样只能在全局配置中设置，例如 `["--effort", "high"]`、`["--agent", "my-agent"]`、`["--trust-workspace"]`。

## 凭证

`secret_env_keys`（项目级允许覆写的密钥）：`KIRO_API_KEY`（headless 认证用的 API Key）。已有登录状态时，登录优先于 `KIRO_API_KEY`。

不使用 API Key 时，进入 Runner 容器后以该 Agent 的 `HOME` 执行一次设备码登录，凭证保存在 `home_dir` 下，各 Agent 互相隔离：

```bash
docker exec -it -u agent -e HOME=/data/home/<agent_id> <runner 容器> kiro-cli login --use-device-flow
# 免费账号（Builder ID / Google / GitHub）：加 --license free
# IAM Identity Center：--license pro --identity-provider https://<start-url>.awsapps.com/start --region <region>
docker exec -u agent -e HOME=/data/home/<agent_id> <runner 容器> kiro-cli whoami
```

## MCP 配置位置

底座不再管理 MCP。MCP 服务器在 Kiro 自己的配置里设置：

- 用户级：`<home_dir>/.kiro/settings/mcp.json`（或在 Runner 中以该 Agent 的 `HOME` 执行 `kiro-cli mcp add ...`）。
- 项目级：工作目录下的 `.kiro/settings/mcp.json`。
- 自定义 agent（`<home_dir>/.kiro/agents/` 或工作目录下的 `.kiro/agents/`）里声明的 MCP 服务器，通过 `extra_args` 的 `--agent <名称>` 选用。

依赖 MCP 工具时可以在 `extra_args` 加 `--require-mcp-startup`，MCP 启动失败时以退出码 3 结束。`home_dir` 默认是 `/data/home/<agent_id>`。

## 开发与测试

测试只依赖标准库，可以脱离宿主运行：

```bash
cd backend
python -m unittest tasknexus_ai_kiro.tests -v
```

`backend/tasknexus_ai_kiro/fixtures/` 下有真实 CLI 输出和按文档手写的输出，说明见该目录的 `README.md`。首轮、续聊、工具调用是真实录制；思考增量、工具被拒绝和 `runError` 来自文档，需要在 Runner 中重新录制。

打包：

```bash
python ops/plugins/build_plugin.py tasknexus-plugin-ai-kiro --strict-imports
```
