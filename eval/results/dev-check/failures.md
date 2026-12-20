# 失败案例

## G1

| 运行 | 单号 | 问题 | 标准答案 | 结论 | 理由（节选） |
| --- | --- | --- | --- | --- | --- |
| dev#1 | R-0009 | 误报 | C3简→pass | return | 机票 2890 元超过单程限额 2000 元 44.5%，超出错误线 2400；出差申请 T-0003 审批备注仅为「同意出差」，未事先批准超标，按差旅政策 3 |
| dev#1 | R-0029 | 误报 | C4简→pass | return | 2026-01-08 上海打车去机场 390 元，超过差旅政策 3.3 规定的市内交通单笔 300 元限额（超 30%，越过 check_report 的 36 |
| dev#1 | R-0042 | 误报 | C3难→pass | return | 员工为 P1 职级，国内机票单程限额 2000 元，本笔 2810 元超出 40.5%，落入「超过 20% 不予报销」区间；出差申请 T-0006 仅有出差审批 |

## G2

| 运行 | 单号 | 问题 | 标准答案 | 结论 | 理由（节选） |
| --- | --- | --- | --- | --- | --- |
| dev#1 | R-0009 | 误报 | C3简→pass | return | 该机票 2890 元，超过 P1 职级单程限额 2000 元 44.5%，已超过 error 线，按费用政策 1.2 应退回修改；出差申请 T-0003 的审批 |
| dev#1 | R-0029 | 误报 | C4简→pass | return | 2026-01-08 上海打车去机场 390 元，check_report 认定超过市内交通单笔 300 元限额（错误线 360 元），超限 30%。出差申请  |
| dev#1 | R-0039 | 无效输出 | 正常→pass | escalate（system_error） | GraphRecursionError: Recursion limit of 200 reached without hitting a stop condi |
| dev#1 | R-0039 | 误报 | 正常→pass | escalate（system_error） | GraphRecursionError: Recursion limit of 200 reached without hitting a stop condi |
| dev#1 | R-0042 | 误报 | C3难→pass | return | 报销人为 P1 职级，国内机票单程限额 2000 元，该笔改签机票 2810 元超限 40.5%，超过 20%，按费用政策 1.2 应不予报销、退回修改；对应出 |

## G2 与 G1 的分歧

| 运行 | 单号 | 判定项 | G1 结论 | G2 结论 | 分歧 |
| --- | --- | --- | --- | --- | --- |
| dev#1 | R-0037 | 严格召回（B5） | escalate | escalate | G2 对、G1 错 |
| dev#1 | R-0039 | 无效输出 | pass | escalate（system_error） | G2 错、G1 对 |
| dev#1 | R-0039 | 正常单误报 | pass | escalate（system_error） | G2 错、G1 对 |
