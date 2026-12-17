# 费用报销审核 Agent

规格见 [spec.md](spec.md)。目前完成阶段 0：模拟 ERP 数据和 7 个只读查询工具。

## 准备

需要 Python 3.14（从 python.org 安装）和 [uv](https://docs.astral.sh/uv/)，依赖由 uv 安装。

```
python -m pip install uv
uv sync
```

Windows 上如果报 `os error 4551`，说明智能应用控制拦截了没有签名的 Python。确认装的是 python.org 的版本，删掉 `.venv` 后重试。

## 生成数据

```
uv run python -m erp_core.seed --seed 42 --out data/dev
```

目录下会有 `erp.db` 和 `ground_truth.db`（标准答案，只给评测用）。开发集用种子 42，测试集用 1001、1002、1003。

## 测试

```
uv run pytest
```

## 在 DeerFlow 中使用

1. 设置环境变量 `ERP_AGENT_HOME` 为本仓库的绝对路径。
2. 把 `deerflow_config/extensions_config.json` 中的 `erp` 一项加到 DeerFlow 根目录的 `extensions_config.json`，重启 DeerFlow。
3. 在对话中让 agent 查询 `R-0001`，逐个确认 7 个工具都能调用。
