# Contributing to Truth-Gate

感谢关注 **Truth-Gate**！欢迎提交 Issue、新语言符号解析器或校验规则 PR。

## 开发环境要求

- Python 3.11+（纯标准库，无需安装第三方运行时依赖）
- Git（用于工作区指纹与 diff 一致性校验测试）

## 本地运行与测试

```bash
# 克隆仓库后进入项目目录
python3 -m unittest discover -s tests -v
```

## 代码规范

- 保持核心引擎与 MCP Server **零第三方依赖**，仅使用 Python 标准库。
- 新增校验维度或语言符号解析规则时，必须在 `tests/` 中补充对应的正例与反例阻断测试。
- 提交前确保 `python3 -W default -m unittest discover -s tests -v` 全部通过且无告警。
