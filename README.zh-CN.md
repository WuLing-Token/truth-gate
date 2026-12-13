# truth-gate

[English](README.md) | 简体中文

[![CI](https://github.com/WuLing-Token/truth-gate/actions/workflows/ci.yml/badge.svg)](https://github.com/WuLing-Token/truth-gate/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

给编程 Agent 用的本地实证门控和 MCP Server。在 Agent 回复用户之前，拿本地工作区的真实状态核对草稿里的每一条声明——缺证据就直接拦住，不放行。

纯 Python 3.11+ 标准库实现，零第三方依赖。

## 接入前后效果实测（60 场景本地基准）

| 对比指标 | 无门控（裸奔 Agent） | 简易脚本检查（仅查 `exit_code` / 文件存在 / `git status`） | 接入 **`truth-gate`** 后 |
| :--- | :--- | :--- | :--- |
| **幻觉 / 无证据声明拦截率（40 项缺陷草稿）** | `0.0%`（0/40） | `22.5%`（9/40） | **`87.5%`**（35/40） |
| **幻觉声明漏放率（越低越好）** | `100.0%` | `77.5%` | **`12.5%`**（直降 **87.5** 个百分点） |
| ↳ 维度 1：未跑 / 改后过期 / `\|\| true` 假通过测试 | `0.0%`（0/10） | `20.0%`（2/10） | **`90.0%`**（9/10） |
| ↳ 维度 2：假路径 / 越界遍历 / 行号 / AST 与二进制 | `0.0%`（0/10） | `10.0%`（1/10） | **`90.0%`**（9/10） |
| ↳ 维度 3：谎称已修复 / 误报未改符号 / 删除核对 | `0.0%`（0/10） | `50.0%`（5/10） | **`80.0%`**（8/10） |
| ↳ 维度 4：假脚本 / 多语言包 / `.env` 变量 / CLI | `0.0%`（0/10） | `10.0%`（1/10） | **`90.0%`**（9/10） |
| **正常合规回复通过率（20 项正常草稿）** | `100.0%` | `85.0%`（`15.0%` 误拦） | **`100.0%`**（`0.0%` 误拦） |
| **额外大模型 Token 消耗与本地延迟** | `0%` | `0%` | **`0%`**（本地平均 `29.2 ms`） |

> **可本地复现**：运行 `python3 scripts/benchmark.py`，在真实临时 Git 仓库中实测 60 个场景（40 项缺陷草稿 + 20 项合规回复，脚本见 [scripts/benchmark.py](scripts/benchmark.py)）。  
> **关于剩余 `12.5%`（5/40）未拦截项的真实边界**：`truth-gate` 只核对确定性本地证据而不臆测语义，因此“跑了只写 `assert 1 == 1` 的水测试”“改了函数但内部逻辑仍有 Bug”“没有任何文件路径/命令锚点的纯口语表达”不会强行拦截，从而把正常交流误伤率控制为 **`0.0%`**。

<details>
<summary>与其他方案对比（仅靠 Prompt / LLM-as-a-Judge / CI）</summary>

| 对比维度 | 仅靠 Prompt / 规则 | LLM-as-a-Judge（模型复核） | CI / Pre-commit | **truth-gate** |
| :--- | :--- | :--- | :--- | :--- |
| **拦截时机** | 生成时软约束 | 回复前或回复后 | 提交或推送后才触发 | **回复用户前硬拦截**（MCP + 可选 `Stop` Hook） |
| **核验依据** | 无（全靠模型自觉） | 另一轮模型推理（仍可能幻觉） | 仅跑代码检查 | **本地确定性事实**（退出码、SHA-256 指纹、AST、`git diff`、清单） |
| **改完代码仍宣称“测试已通过”** | ❌ 常未运行就放行 | ❌ 不知道跑完后又改了文件 | ⚠️ 推送后才暴露 | ✅ **自动过期拦截（`STALE_RECEIPT`）**，防 `true`/`echo` 伪造 |
| **编造路径、行号或函数名** | ❌ 幻觉高发区 | ❌ 不查真实 AST 易漏判 | ❌ 不检查回复文案 | ✅ **核对真实文件、AST 与行号重叠**（排除注释/字符串伪命中） |
| **宣称“已修复某函数”却未改到** | ❌ 不查 Diff | ❌ 易被相邻上下文误导 | ❌ 不对照回复与 Diff | ✅ **对齐 `git diff` 与 AST 区间**（支持暂存、已提交与删除） |
| **编造脚本、依赖包或环境变量** | ❌ 经常随口编造 | ❌ 凭训练记忆臆测 | ⚠️ 运行到该步才报错 | ✅ **直查多语言清单、`.venv`、`Makefile`、`.env` 与 `PATH`** |
| **可验证的放行凭证** | ❌ 无 | ❌ 主观打分 | ⚠️ 仅绑定提交状态 | ✅ **HMAC 签名 `gate_token`**（绑定回复内容与当前工作区状态） |
| **额外成本与依赖** | 零成本 | 额外 Token 与延迟 | 分钟级等待 | **0 Token、本地均耗时 ~29 ms、纯 Python 3.11+ 标准库零依赖** |

</details>

## 检查什么

1. **测试 / 构建 / Lint / 类型检查回执**  
   通过 `truth_gate_run_command` 执行命令，记录退出码并比较运行前后的工作区 SHA-256 指纹。运行期间核验输入发生变化，会产生 `WORKSPACE_CHANGED_DURING_RUN`；运行结束后的改动产生 `STALE_RECEIPT`，两者都需要在输入稳定后重跑。生成文件可通过 `ignored_paths` 排除。管道、`||` 和命令列表的最终退出码可能掩盖前面失败，不能作为成功证据；正常的 `&&` 检查链仍受支持。
2. **文件路径、行号与符号**  
   核对引用的路径是否存在、行号有没有越界、函数或类在不在文件里（Python 走 `ast` 解析，JS/TS/Go/Rust 等按声明和词边界匹配）。
3. **Git diff 一致性**  
   把“已修复 / 已修改 / 已新增 / 已删除”这类说法和 `git status`、`git diff`（可选 `base_ref..HEAD`）对齐。符号级核对结合 Python AST 行区间与实际改动行，不会被相邻的未改动上下文带偏。
4. **本地脚本、依赖与环境变量**  
   读取 `package.json`、`pyproject.toml`、`requirements.txt`、`Makefile`、`.env` / 进程环境变量和 `PATH` 可执行文件，拦住随口编出来的脚本名、包名和环境变量。

## 拦截效果示例

如果 Agent 还没跑测试、也没动过 `src/auth.py`，就准备回复 `“所有测试已通过，已修复 src/auth.py 中的 verify_token”`：

```json
{
  "decision": "BLOCKED",
  "allowed": false,
  "policy": "STRICT_BLOCK",
  "failed_count": 2,
  "findings": [
    {
      "dimension": "command_receipt",
      "status": "FAIL",
      "code": "MISSING_RECEIPT",
      "message": "No execution receipt found for 'test' claim: '所有测试已通过'."
    },
    {
      "dimension": "diff_consistency",
      "status": "FAIL",
      "code": "UNMODIFIED_FILE",
      "message": "Claimed 'src/auth.py' was fixed, but git diff shows it is untouched."
    }
  ],
  "missing_evidence": [
    {
      "code": "MISSING_RECEIPT",
      "suggested_tool": "truth_gate_run_command",
      "suggested_args": { "command": "pytest", "category": "test" }
    }
  ],
  "gate_token": null
}
```

等代码真的改完、测试也在当前工作区跑通后，再调一次 `truth_gate_verify_response` 才会拿到 `"decision": "APPROVED"` 和绑定当前工作区指纹的 `gate_token`。

## 宿主适配

| 宿主 | 传输方式 | 配置文件 / 接入方式 | 详细说明 |
| :--- | :--- | :--- | :--- |
| **ChatGPT**（Codex CLI / Connectors） | `stdio` / `http` | `~/.codex/config.toml` + `POST /mcp` | [adapters/chatgpt](adapters/chatgpt/README.md) |
| **Claude**（Claude Code / Desktop） | `stdio` | `.mcp.json` + 可选 `Stop` Hook 强制拦截 | [adapters/claude](adapters/claude/README.md) |
| **Antigravity**（IDE / CLI / SDK） | `stdio` / `http` | `.agents/mcp_config.json` / `McpStdioServer` | [adapters/antigravity](adapters/antigravity/README.md) |
| **GrokBuild**（CLI / IDE） | `stdio` | `~/.grok/config.toml` / `.cursor/mcp.json` | [adapters/grokbuild](adapters/grokbuild/README.md) |

一行命令即可在目标项目里生成对应宿主的配置文件：

```bash
python3 -m truth_gate.cli --workspace /path/to/your/project init claude
python3 -m truth_gate.cli --workspace /path/to/your/project init chatgpt
python3 -m truth_gate.cli --workspace /path/to/your/project init antigravity
python3 -m truth_gate.cli --workspace /path/to/your/project init grokbuild
```

需要通过 Streamable HTTP 接入的宿主（例如 ChatGPT Connectors 或 Antigravity `serverUrl`），可直接启动 HTTP 模式：

```bash
python3 -m truth_gate.mcp_server \
  --workspace /path/to/your/project \
  --transport http \
  --host 127.0.0.1 \
  --port 8765 \
  --auth-token "your-secret-token"
```

## MCP 工具

- `truth_gate_run_command`：在工作区跑命令并签发带指纹的回执
- `truth_gate_verify_response`：校验草稿回复，返回 `APPROVED` + `gate_token`，或 `BLOCKED` + `missing_evidence`
- `truth_gate_check_references`：批量预检文件路径、行号和符号
- `truth_gate_ledger_status`：查看当前台账里的回执是否过期，以及 Git 变更文件
- `truth_gate_clear_ledger`：清空当前会话台账

## 命令行用法

```bash
python3 -m truth_gate.cli --workspace . run "pytest" --category test
python3 -m truth_gate.cli --workspace . verify --text "测试已通过，修改了 src/auth.py。"
python3 -m truth_gate.cli --workspace . status
```

## 运行测试

```bash
python3 -W default -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
