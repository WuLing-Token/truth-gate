# Truth-Gate

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-zero%20(stdlib)-brightgreen.svg)](#)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Truth-Gate** 是一款面向 AI 编程 Agent 的**严格阻断式实证门控引擎与通用 MCP Server**。

它不靠“提醒模型注意诚实”的软约束，而是通过**本地实证回执台账 + 工作区指纹防过期 + 四维硬校验门控**，在 Agent 向用户输出结论前强制核验每一条可验证声明：没有实时本地证据，就返回 `BLOCKED` 与结构化补证清单，逼迫 Agent 补跑验证或修正表述。

---

## 为什么需要 Truth-Gate？

AI Agent 在长对话或多步工具调用中，最常见的问题不是“不会写代码”，而是**跳步验证与凭记忆汇报**：
- 刚改完代码还没重跑测试，就声称“所有测试已通过”；
- 凭印象写出一个不存在的文件路径、行号或函数名；
- 声称“已修复某模块”，但 `git diff` 里根本没有对应改动；
- 编造不存在的 `npm` 脚本、依赖包或环境变量。

Truth-Gate 把“输出前核验”变成一套独立、确定性的本地门控协议。

---

## 四大校验维度

| 维度 | 校验内容 | 阻断条件示例 |
| :--- | :--- | :--- |
| **1. 测试与构建回执 (`command_receipt`)** | 核对测试、构建、Lint、类型检查是否有本地 `exit_code == 0` 回执，并绑定工作区内容指纹 | `MISSING_RECEIPT` / `FAILED_RECEIPT` / `STALE_RECEIPT`（改了文件未重跑）/ `EXPIRED_RECEIPT` |
| **2. 文件与代码引用 (`code_reference`)** | 校验路径是否存在且不越界、行号区间是否越界，Python 用 `ast` 解析类/方法/函数，多语言匹配符号声明 | `FILE_NOT_FOUND` / `LINE_OUT_OF_RANGE` / `SYMBOL_NOT_FOUND` |
| **3. 修改落地一致性 (`diff_consistency`)** | 将“已修复 / 已修改 / 已新增 / 已删除”等声明与 `git status`、`git diff`（含暂存区及可选 `base_ref..HEAD`）交叉核对 | `NO_WORKSPACE_CHANGES` / `UNMODIFIED_FILE` / `SYMBOL_NOT_IN_DIFF` |
| **4. 本地环境与依赖 (`env_dependency`)** | 检查 `package.json`、`pyproject.toml`、`requirements.txt`、`Makefile`、`.env` / 进程环境变量与 `PATH` 可执行文件 | `MISSING_SCRIPT` / `MISSING_DEPENDENCY` / `MISSING_ENV_VAR` / `MISSING_EXECUTABLE` |

---

## 架构与目录结构

```text
truth-gate/
├── .github/
│   ├── ISSUE_TEMPLATE/         # Bug / Feature Issue 模板
│   └── workflows/ci.yml        # Python 3.11-3.13 自动 CI
├── truth_gate/
│   ├── __init__.py             # 公共 API 导出
│   ├── models.py               # Claim / Receipt / Finding / GateVerdict 数据模型
│   ├── ledger.py               # 工作区指纹计算与命令回执台账
│   ├── claim_extractor.py      # 中英双语声明提取器
│   ├── engine.py               # TruthGateEngine 严格阻断编排引擎
│   ├── mcp_server.py           # 纯标准库 JSON-RPC 2.0 MCP Server (stdio)
│   ├── cli.py                  # 本地 CLI 调试工具
│   └── verifiers/              # 四维校验器实现
├── tests/
│   ├── test_engine.py          # 四维校验单元测试
│   └── test_mcp_server.py      # MCP stdio 协议端到端测试
├── mcp_config.example.json     # MCP 客户端配置示例
├── pyproject.toml              # 零依赖打包配置
├── CHANGELOG.md
├── CONTRIBUTING.md
└── LICENSE
```

---

## 快速开始

### 1. 接入通用 MCP 客户端

本项目**纯 Python 3.11+ 标准库实现，零第三方依赖**。克隆仓库后，直接将以下配置添加到支持 MCP 的客户端（如 Cursor、Windsurf、Claude Desktop、Claude Code 或自研 Agent 宿主）：

```json
{
  "mcpServers": {
    "truth-gate": {
      "command": "python3",
      "args": [
        "-m",
        "truth_gate.mcp_server",
        "--workspace",
        "/path/to/your/project"
      ],
      "env": {
        "PYTHONPATH": "/path/to/truth-gate"
      }
    }
  }
}
```

或使用可编辑安装：

```bash
pip install -e . --no-build-isolation
truth-gate-mcp --workspace /path/to/your/project
```

### 2. 配置 Agent 门控约束

在你的 Agent 系统提示词或项目规则（如 `.cursorrules` / `CLAUDE.md` / `AGENTS.md`）中加入：

> 在向用户发送包含“测试通过 / 构建成功 / 已修复 / 代码路径或符号引用 / 依赖或脚本说明”的最终回复前，必须先调用 `truth_gate_verify_response`。若返回 `BLOCKED`，禁止输出该回复，必须按 `missing_evidence` 清单补跑验证或修正内容，直到获得 `APPROVED`。

---

## MCP 工具接口

| 工具名 | 说明 |
| :--- | :--- |
| `truth_gate_run_command` | 在工作区执行验证命令并签发绑定当前工作区指纹的本地回执 |
| `truth_gate_verify_response` | **严格阻断门控主入口**：校验候选回复，通过返回 `APPROVED` + `gate_token`，失败返回 `BLOCKED` + `missing_evidence` |
| `truth_gate_check_references` | 批量预检文件路径、行号范围与符号是否存在 |
| `truth_gate_ledger_status` | 查看当前会话回执状态（`fresh` / `stale_reason`）与 Git 变更文件 |
| `truth_gate_clear_ledger` | 清空当前会话的回执台账 |

---

## 本地 CLI 用法

```bash
# 1. 运行测试并记录回执
python3 -m truth_gate.cli --workspace . run "pytest" --category test

# 2. 校验候选回复
python3 -m truth_gate.cli --workspace . verify --text "所有测试已通过，修复了 src/auth.py 中的 verify_token。"

# 3. 查看台账与工作区指纹状态
python3 -m truth_gate.cli --workspace . status
```

---

## 运行测试

```bash
python3 -W default -m unittest discover -s tests -v
```

## 开源协议

[MIT License](LICENSE)
