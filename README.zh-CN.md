[English](README.md) | [简体中文](README.zh-CN.md)

# codex-build

这个 Antigravity 技能将代码实现和审查交给本机 Codex CLI。Antigravity 负责澄清需求、决定设计取舍并独立验收。Codex 按已批准的施工单修改代码、运行自测，也可执行只读审查。

## 工作原理

`handoff.py` → `codex_worker.py` → `codex exec`

- 每次派工时，`handoff.py` 在 `127.0.0.1` 上打开临时端口，使用本次生成的 Bearer 令牌验证发往 A2A 1.0 JSON-RPC 端点的请求。结果通过一条流返回，派工结束后端口自动关闭，调用方无需轮询。
- 执行器通过 `developer_instructions` 注入反防御性编程约束。Codex 信任内部不变量，在指定边界处理异常，运行验证，并报告实际改动和验证结果。
- 执行模式默认使用 `workspace-write` 沙箱。原生 `codex exec review` 默认使用 `read-only`，可审查未提交改动、相对基线分支的改动、指定提交，或接受自定义审查指令。执行器传入 `--skip-git-repo-check`，因此也可在非 Git 工作区运行，无需持久化信任设置。

## 安装

Python 桥接脚本可跨平台运行，需要 Python 3.11+、`uv` 和 `codex` CLI。在仓库根目录用 PowerShell 运行安装脚本。默认安装目录为 `%USERPROFILE%\.gemini\config\skills\codex-build`。如需自选目录，改用第二条命令。

```powershell
.\install.ps1
.\install.ps1 -TargetDir 'C:\skills\codex-build'
```

## 使用方法

在 Antigravity 中输入 `/codex-build` 并说明需求，也可引用当前对话中已确认的计划。编写或修改代码、实现功能、重构、修复 Bug、补写测试或审查代码的请求也会自动触发技能。如果只要求计划，交付计划后会等待下一步指令。

如需直接调用，在仓库根目录打开 PowerShell。将 `$project` 指向目标工作区，`$plan` 指向已有的 UTF-8 施工单。以下命令是独立示例，按需替换会话 ID、提交 SHA 和自定义审查文件路径。

```powershell
$bridge = '.\scripts\handoff.py'
$project = 'C:\work\my-project'
$plan = 'C:\plans\build.md'

uv run --script $bridge --workspace $project --plan $plan --dry-run
uv run --script $bridge --workspace $project --mode exec --plan $plan
uv run --script $bridge --workspace $project --session-id '<thread_id>' --plan $plan
uv run --script $bridge --workspace $project --plan $plan --sandbox workspace-write --ephemeral --timeout 300

uv run --script $bridge --workspace $project --mode review --uncommitted
uv run --script $bridge --workspace $project --mode review --base main
uv run --script $bridge --workspace $project --mode review --commit '<sha>'
uv run --script $bridge --workspace $project --mode review --plan 'C:\plans\review.md'

uv run --script $bridge --check-health '<thread_id>'
uv run --script $bridge --check-health
```

`--dry-run` 检查本机可执行文件和调用参数，无需启动 Codex。`--ephemeral` 表示不保存本次会话。`--timeout` 以秒为单位。每次审查只选一个目标，自定义审查只用 `--plan` 指定目标。

## 会话交接

同阶段返工时，使用报告中 `[SESSION]` 的线程 ID 续接，只发送需要修正的内容。`--check-health` 读取本地会话文件，不消耗模型 token，也不启动 A2A 服务。省略 ID 时检查最近五个会话。先完成并验收当前回合，再决定是否换窗。

| 触发条件 | 换窗时机与操作 |
| --- | --- |
| 达到压缩上限 | 默认累计压缩 `>= 4` 次时出现 `[HANDOFF_REQUIRED]`。让旧会话趁缓存仍热写好交接单，下次调用省略 `--session-id`。 |
| 大阶段切换 | 上下文 `>= 150K` token 或已压缩 `>= 1` 次时，标记为 `phase_shift_eligible`。此时若阶段、目标、模块或方案也发生变化，让旧会话趁热写单并换窗。 |
| 冷缓存续接 | 空闲 `>= 10m` 时先检查健康状态。若上下文同时 `> 150K`，标记为 `cache_likely_cold`。上一阶段已完成时由 Antigravity 写单并换窗。半途中断默认续接，仅在 `cold_resume_high_pressure`（上下文 `> 200K` 或压缩 `>= 3` 次）时换窗。 |

交接单应单列已失败的方案及其原因，避免新会话重试同一路径。[交接模板](resources/handoff-template.md)

## 环境变量

| 变量 | 设置后的作用 | 默认值 |
| --- | --- | --- |
| `CODEX_BUILD_MODEL` | 锁定 Codex 使用的模型。 | 沿用 Codex 配置 |
| `CODEX_BUILD_REASONING_EFFORT` | 将推理强度锁定为 `low`、`medium`、`high` 或 `xhigh`。 | 沿用 Codex 配置 |
| `CODEX_BUILD_COMPACTION_THRESHOLD` | 设置触发换窗的累计压缩次数，取正整数。 | `4` |

## 仓库结构

仓库中的技能文件沿用 Antigravity 安装后的目录布局。测试位于 `tests/`，从仓库根目录运行。

| 路径 | 用途 |
| --- | --- |
| `SKILL.md`、`PROMPT.txt` | Antigravity 派工规则与简短调用提示词 |
| `resources/handoff-template.md` | 新会话使用的七节交接模板 |
| `scripts/handoff.py`、`scripts/codex_worker.py` | 流式桥接与命令行入口，以及调用 Codex 的执行器 |
| `install.ps1` | 将技能文件、资源和 Python 脚本复制到安装目录 |
| `tests/test_handoff.py`、`tests/test_codex_worker.py` | 桥接层与执行器的测试 |
| `README.md`、`README.zh-CN.md`、`.gitignore` | 中英文文档与 Python 文件忽略规则 |

## 运行测试

```powershell
uv run --with "a2a-sdk[http-server]==1.3.1" --with "uvicorn==0.54.0" python -m unittest discover -s tests -p "test_*.py" -v
```
