# 分诊标签

技能使用五个规范分诊角色。本文件将这些角色映射到本仓库 Issue 追踪器中实际使用的标签字符串。

| 技能中的标签           | 本追踪器中的标签     | 含义                             |
| ---------------------- | -------------------- | -------------------------------- |
| `needs-triage`         | `needs-triage`       | 维护者需要评估此 Issue           |
| `needs-info`           | `needs-info`         | 等待报告者补充信息               |
| `ready-for-agent`      | `ready-for-agent`    | 已完整描述，可交给 AFK 代理执行  |
| `ready-for-human`      | `ready-for-human`    | 需要人工实现                     |
| `wontfix`              | `wontfix`            | 不予处理                         |

当技能提及某个角色（如"应用 AFK-ready 分诊标签"），使用本表中对应的标签字符串。

编辑右列以匹配你实际使用的标签体系。

## 状态标签

`completed` 是**状态标签**（不属于分诊角色）：PR 合入 `building`/`sim` 后为关联 issue 添加，表示代码已完成；issue 保持打开，待合入 `main` 时连同关闭。
