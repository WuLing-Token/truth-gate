# truth-gate

[English](README.md) | 简体中文

[![CI](https://github.com/WuLing-Token/truth-gate/actions/workflows/ci.yml/badge.svg)](https://github.com/WuLing-Token/truth-gate/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

给编程 Agent 用的本地实证门控和 MCP Server。在 Agent 回复用户之前，拿本地工作区的真实状态核对草稿里的每一条声明——缺证据就直接拦住，不放行。

纯 Python 3.11+ 标准库实现，零第三方依赖。

## 检查什么

1. **测试 / 构建 / Lint / 类型检查回执**  
   通过 `truth_gate_run_command` 跑完命令后，会记下退出码和当前工作区的 SHA-256 指纹。只要后面又改了文件，旧回执会直接失效（`STALE_RECEIPT`），必须重跑。
2. **文件路径、行号与符号**  
   核对引用的路径是否存在、行号有没有越界、函数或类在不在文件里（Python 走 `ast` 解析，JS/TS/Go/Rust 等按声明和词边界匹配）。
3. **Git diff 一致性**  
   把“已修复 / 已修改 / 已新增 / 已删除”这类说法和 `git status`、`git diff`（可选 `base_ref..HEAD`）对齐。符号级核对只看改动行和 hunk 标题，不会被相邻的未改动上下文带偏。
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

## 接入 MCP

克隆仓库后，把下面这段配置加进支持 MCP 的客户端（Cursor、Windsurf、Claude Desktop、Claude Code 或自研 Agent）：

```json
{
  "mcpServers": {
    "truth-gate": {
      "command": "python3",
      "args": ["-m", "truth_gate.mcp_server", "--workspace", "/path/to/your/project"],
      "env": {
        "PYTHONPATH": "/path/to/truth-gate"
      }
    }
  }
}
```

或者本地安装后直接用命令启动：

```bash
pip install -e . --no-build-isolation
truth-gate-mcp --workspace /path/to/your/project
```

在项目规则文件（`CLAUDE.md`、`.cursorrules`、`AGENTS.md` 等）里补一句约束：

> 最终回复只要提到“测试/构建通过”“已修改/已修复”或引用了本地路径、符号、脚本，发送前必须先调用 `truth_gate_verify_response`。返回 `BLOCKED` 时不要回复用户，按 `missing_evidence` 补跑验证或改掉不实表述，直到返回 `APPROVED`。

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
