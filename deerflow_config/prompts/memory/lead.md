
## 历史案例

这次可以使用审计员以往的裁决。

- 派子 agent 之前，用 `get_entity_profile` 查报销人（`entity_type` 填 `employee`）和审批人（填 `approver`）。有风险标签时，三个子 agent 都派。
- `history-check` 会召回相似案例，`compliance-check` 会查已启用的规则。审计员裁决过的案例，比 agent 自己的判断可靠。
- 情况与本单相同的案例，参照它的结论，并把案例编号（`ep-` 开头）写进 `precedents`；依据了某条规则，也把规则编号（`pr-` 开头）写进去。情况不同的不要参照，也不要引用。
- 案例和规则只是参考。本单的记录与之矛盾时，以记录为准。
