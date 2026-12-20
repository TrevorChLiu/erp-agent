# 费用报销审核 Agent

规格见 [spec.md](spec.md)。目前完成：

- 阶段 0：模拟 ERP 数据和 7 个只读查询工具（`erp_core/seed`、`erp_core/db.py`）
- 阶段 1：确定性政策引擎和 `check_report` 工具（`erp_core/policy_engine`）
- 阶段 2：审计 agent、结论校验和批量审单（`skills/`、`deerflow_config/`、`erp_core/audit`、`eval/`），已用 DeepSeek 试跑，完整开发集还没跑
- 阶段 3：三层记忆和模拟审计员的学习循环（`erp_core/memory`、`eval/feedback.py`），还没用真实模型跑过
- 阶段 4：政策文档和检索（`erp_core/policy_rag/`），G1、G2 组可用 `search_policy`，还没用真实模型跑过
- 阶段 5：完整评测（`eval/run.py`），四组对比、置信区间、学习曲线和泄露检查，还没用真实模型跑过

## 流程

### 审单总流程

```mermaid
flowchart TD
    seed["erp_core/seed/<br/>事先生成数据"] --> data[("data/dev/*.db<br/>业务数据、标准答案")]
    data -. 抽样 .-> audit["eval/audit.py<br/>审单入口"]
    audit --> home["deerflow_config/home.py<br/>生成运行配置"]
    skill["skills/expense-audit/SKILL.md"] --> home
    prompts["deerflow_config/prompts/*.md"] --> home
    home --> cfg[("data/runs/运行编号/home/<br/>config.yaml 等")]
    audit -- 启动 DeerFlow --> lead["DeerFlow lead agent<br/>按 SKILL.md 审单"]
    cfg --> lead
    lead <-->|"经 deerflow_config/deepseek.py"| llm(["DeepSeek"])
    lead -- task --> subs["3 个子 agent<br/>prompts/*.md"]
    lead -- 调用工具 --> server["mcp_server/server.py<br/>所有工具的入口"]
    subs -- 调用工具 --> server
    server --> db["erp_core/db.py<br/>按时点查数据"]
    server --> engine["erp_core/policy_engine/<br/>规则检查"]
    server --> auditmod["erp_core/audit/<br/>日志、校验结论"]
    server -->|G1、G2| rag["erp_core/policy_rag/<br/>政策检索"]
    server -->|G2| memory["erp_core/memory/<br/>三层记忆"]
    rag --> policy["policy_rag/policy.md"]
    memory --> memdb[("data/runs/运行编号/memory.db")]
    audit -->|"G2，每审完一张"| feedback["eval/feedback.py<br/>模拟审计员裁决"]
    feedback --> memory
    db --> erp[("erp.db")]
    auditmod --> erp
    auditmod --> log[("audit_log.db")]
    erp --> report["eval/trace.py、score.py<br/>整理过程、评分"]
    report --> runs[("data/runs/运行编号/<br/>过程和评分")]
```

agent 只能通过 `server.py` 的工具接触数据，查询、计算和校验都在本仓库的代码里完成。标准答案只有抽样和评分时读取，agent 碰不到。

### 一次工具调用

```mermaid
flowchart TD
    agent["lead 或子 agent"] --> server["mcp_server/server.py"]
    server -->|check_report| engine["policy_engine/engine.py<br/>规则检查"]
    server -->|"审批、员工统计"| stats["policy_engine/stats.py"]
    server -->|其他查询| db["erp_core/db.py<br/>按时点查数据"]
    server -->|"search_policy（G1、G2）"| retrieval["policy_rag/retrieval.py<br/>找相关条款"]
    server -->|"记忆工具（G2）"| store["erp_core/memory/store.py<br/>按时点读记忆"]
    server -->|每次都记| calllog["erp_core/audit/call_log.py"]
    retrieval --> policy["policy_rag/policy.md"]
    store --> memdb[("memory.db")]
    engine --> limits["policy_engine/limits.py<br/>查限额、比较"]
    engine --> db
    stats --> engine
    db --> erp[("erp.db，只读")]
    calllog --> logdb[("audit_log.db")]
```

返回结果的格式定义在 `erp_core/models.py`。

### 提交结论

```mermaid
flowchart TD
    lead["lead agent"] -->|submit_decision| server["mcp_server/server.py"]
    server --> submit["erp_core/audit/submit.py<br/>逐项核对"]
    submit --> decision["audit/decision.py<br/>格式、应得结论"]
    submit --> calllog["audit/call_log.py<br/>证据查到过吗"]
    submit --> engine["policy_engine/engine.py<br/>命中都回应了吗"]
    submit --> rag["policy_rag/<br/>条款存在吗"]
    calllog --> logdb[("audit_log.db")]
    rag --> policy["policy_rag/policy.md"]
    submit -->|通过| erp[("erp.db<br/>audit_decision 表")]
    submit -->|"通过，G2"| memory["erp_core/memory/<br/>记下 agent 的结论"]
    submit -->|不通过| retry["退回 lead 改一次<br/>再错就转人工"]
```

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

数据里埋了三条没有写进政策的惯例：展会期间住宿超标、航班取消改签的机票超标、出差当天打车去机场超标，审计员都一贯放行（spec 3.4 附加要求 6）。agent 只能从记忆里学到它们，这是比较 G1 和 G2 的关键。生成器改过之后要重新生成，之前的运行结果对应的是旧数据。

## 测试

```
uv run pytest
```

## 用 agent 审单

### 安装 DeerFlow（只做一次）

DeerFlow 可以装在任意目录，版本固定。下面用 `<deer-flow>` 表示它的路径：

```
git -c core.longpaths=true clone https://github.com/bytedance/deer-flow.git <deer-flow>
git -C <deer-flow> -c core.longpaths=true checkout 9a6a6089b1b911595edbb06b3809a07440abde27
uv sync --project <deer-flow>/backend --frozen --python 3.14 --no-managed-python --no-install-package onnxruntime
```

跳过 onnxruntime 是因为 DeerFlow 锁定的版本不支持 Python 3.14，它只用于解析部分文件，审单用不到。

### 配置 API key

把 `.env.example` 复制为 `.env`，填入 DeepSeek 的 API key。`.env` 不会进 git。

### 运行

用 DeerFlow 的 Python，在本仓库根目录执行：

```
<deer-flow>/backend/.venv/Scripts/python -m eval.audit --reports R-0006
<deer-flow>/backend/.venv/Scripts/python -m eval.audit --sample 30
<deer-flow>/backend/.venv/Scripts/python -m eval.audit --sample 30 --group G1
<deer-flow>/backend/.venv/Scripts/python -m eval.audit --sample 30 --group G2
```

`--group` 选实验组，默认 G0（只有 agent）。`--group G1` 加政策检索。`--group G2` 再加记忆：按提交时间一张一张审，每审完一张就按标准答案模拟审计员裁决并写入记忆，所以只能串行，比默认的 G0 慢得多。

`--sample 30` 抽 30 张，每类异常都覆盖。每张单的完整过程、结论和评分写入 `data/runs/<run_id>/`。中断后用同一个 `--run-id` 重跑，会跳过已完成的单。

每次运行先把 `erp.db` 复制到 `data/runs/<run_id>/data/`，在副本上审，原数据集不会被改动。结论保存在副本的 `audit_decision` 表，工具调用记录在同目录的 `audit_log.db`。

### 完整评测

一条命令跑 R（只用规则引擎）、G0、G1、G2 四组，输出对比表、置信区间、学习曲线和失败案例（spec 第 9 节）：

```
<deer-flow>/backend/.venv/Scripts/python -m eval.run --groups R,G0,G1,G2 --data test --name final
<deer-flow>/backend/.venv/Scripts/python -m eval.run --groups G1,G2 --data dev --limit 50 --name dev-check
```

`--data test` 用三个测试集，种子 1001 再重复两次（`--extra-runs` 可改）。`--limit` 每个数据集只审前 N 张。`--parallel` 控制同时进行几次运行，默认 3；G2 每次运行内部总是一张一张审。

汇总在 `eval/results/<name>/`：`report.md` 是报告，`failures.md` 是判错的单，`learning_curve.svg` 是学习曲线。用同一个 `--name` 重跑会续跑，已审完的单不再调用模型。改了提示词或政策后不能接着用原来的名字，要换一个 `--name` 重新评测。

完整评测在测试集上共审约 4500 张次，花费和时间都不少，先用 `--data dev --limit 50` 试跑，并避开 DeepSeek 的高峰时段。
