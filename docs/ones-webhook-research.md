# ONES 外部通知 Webhook：事件目录、实收报文与路由建议

**结论：需求和缺陷创建都发 `create_task`，用 `issue_type_uuid` 拆分；缺陷修复、重开、需求进入测试都是 `update_task_status`，用状态 UUID 判定；改派是 `update_task_assign`，新负责人取 `raw_message.new_value`。** 本次联调需求的工作流没有「产品验收」节点，不能用「测试通过」或「已发布」冒充，以实际业务项目的工作流为准。

范围：2026-12-16–17 UTC，ONES 中国公有云、授权租户、专用联调项目，传统「外部通知 → 监听器」。两轮均通过 Playwright 操作界面、由受控接收器捕获回调。**24 个可选事件中，21 个观察到同名回调，2 个操作成功但实收其他事件，1 个因没有可选产品未验证。两轮共收到 41 条样本，覆盖 22 个不同的 `event_type`。** 这些结论不外推到其他部署和历史版本，也不适用于[开放平台插件事件][plugin]或代码仓库集成 Webhook。

## 1. 事件目录与操作路径

配置入口：**配置中心 → 团队配置 → 外部通知 → 监听器 → 创建监听器 → 指定事件**。订阅键与表单复选框值、同源请求 `…/webhook/list/issue?webhook_type=1` 的 `issue_field_list[].uuid` 逐项核对；收到什么以 `messages[].event_type` 为准。范围只有「全部 / 指定工作项类型」，没有项目筛选；生产接收助手应按业务要求自行过滤项目。

除特别说明外，下表操作都从工作项详情开始。计数汇总两轮；同一条报文只计入其实际事件类型，不同时计到界面操作的订阅键上。

| 界面事件 | 订阅键 | 怎么触发／前置条件 | 实收结果 |
| --- | --- | --- | --- |
| 创建工作项 | `create_task` | 项目「提需求 / 提缺陷」→ 填标题 → 确定；用 `issue_type_uuid` 区分。 | 同名 2 条 |
| 设置关联执行结果 | `related_plan_case` | 测试管理 → 测试计划 → 打开计划中的用例 → 用例执行「关联缺陷」→ 选缺陷并确定。要求用例已加入计划，有可关联的执行结果；不是编辑用例库原用例。[测试计划手册][test-plan] | 同名 1 条 |
| 设置关联用例库用例 | `related_test_case` | 测试管理 → 用例库 → 打开原用例 →「关联工作项」→ 选合成需求并确定；不是计划中某一次执行。[详情页配置][issue-layout] | 同名 1 条 |
| 设置截止时间 | `set_task_deadline` | 属性「截止日期」→ 选择日期。 | 同名 1 条 |
| 工作项提醒 | `task_notice` | 项目设置 → 工作项类型 → 工作项提醒 → 添加规则；实测限测试缺陷 `WLSQ-16`、仅站内通知、更新时间后 2 分钟，再改标题使其达到提醒时间。[提醒手册][reminder] | 同名 2 条：一条单项形态、一条批量形态。保存规则或更改日期本身不算触发提醒。 |
| 设置工作项关联测试计划 | `task_related_testcase_plan` | 测试计划设置 → 执行配置 → 启用「需求跟踪」并点「更新信息」；再在「需求跟踪 → 关联需求」选需求，确认后矩阵出现该需求。[测试计划手册][test-plan] | 同名 1 条 |
| 设置工作项关联 Wiki 页面 | `task_related_wiki_page` | 「更多 → 关联 Wiki 页面」→ 选可访问的页面并确定。 | 同名 1 条 |
| 变更工作项类型 | `update_issue_type` | 「更多 → 变更工作项类型」→ 选目标类型、映射状态，最后确认。本次同一工作项从缺陷变为需求，界面显示全部变更成功。 | **未收到同名键**；收到 `update_task_other_property`（`field007` 工作项类型）和 `update_task_status`（该操作同时映射到了新状态）各 1 条。 |
| 变更父工作项 | `update_sub_issue_type_parent` | 子工作项页签 →「父工作项 → 添加父工作项」→ 选另一条符合层级结构的父项。本次新父项替换旧父项。 | **实收 `update_parent`** 1 条，未收到订阅键同名报文。 |
| 设置预估工时 | `update_task_access_manhour` | 「工时 → 工时信息 → 预估工时」填入小时数。实测简单模式；汇总模式按成员填写。[工时配置][worklog] | 同名 1 条；还带出剩余工时变化。 |
| 更改负责人 | `update_task_assign` | 「负责人」选另一名联调用户；使用新负责人 UUID。 | 同名 1 条；还带出关注者变化。 |
| 更改工作项描述 | `update_task_description` | 编辑「描述」并保存；实测空 → 文本。 | 同名 1 条 |
| 新增评论 | `update_task_message` | 动态区域「评论」→ 写评论并发送。 | 同名 1 条 |
| 更改自定义属性 | `update_task_other_property` | 属性「是否线上缺陷」从未设置选为「否」；第二轮还收到类型变更的 `field007`。 | 同名 2 条 |
| 更改优先级 | `update_task_priority` | 详情顶部「优先级」由「普通」改为「最高」。 | 同名 1 条 |
| 更改所属产品 | `update_task_product` | 项目设置 → 工作项类型 →「添加属性到工作项类型」，将「所属产品」加到联调缺陷的本地布局；随后在工作项详情选可访问的产品，不等于改「所属模块」。[产品管理手册][product] | **未触发、未验证**。字段已启用并打开下拉，界面显示「暂无匹配结果」，不能保存实际产品变更。 |
| 更新登记工时 | `update_task_record_manhour` | 「工时 → 成员工时 → 添加成员登记工时」→ 填实际时长并确定；实测新增 1 小时。[工时配置][worklog] | 同名 1 条；自动扣减剩余工时另发一条。 |
| 设置关联工作项 | `update_task_related_task` | 顶部「关联工作项」→ 选关系和另一条工作项并确认；不是父子层级。[关联关系说明][issue-links] | 同名 2 条，一次操作在两端工作项各发一条。 |
| 更新剩余工时 | `update_task_remaining_manhour` | 「工时 → 工时信息 → 剩余工时」直接修改；预估和登记操作也可能联动它。 | 同名 4 条：手动改 2 条、预估/登记联动各 1 条。 |
| 设置所属迭代 | `update_task_sprint` | 顶部「所属迭代」→ 选项目内已存在的测试迭代；不是编辑迭代本身。 | 同名 1 条 |
| 更新工作项状态 | `update_task_status` | 「当前状态 → 选择步骤更改状态」；变更类型时如映射到了新状态也可触发。 | 同名 11 条：直接迁移 10 条，类型变更联动 1 条。 |
| 更改工作项标题 | `update_task_title` | 编辑标题，提交或让输入框失焦。 | 同名 3 条，含两条复测正对照。 |
| 新增/取消关注工作项 | `update_task_watcher` | 可从工作项关注者操作复验；本次报文来自改派时系统自动增加关注者，未单独验证手动取消关注。 | 同名 1 条 |
| 上传文件 | `upload_task_file` | 「文件」区点击上传 → 选本地合成文本文件 → 确定，进度显示已上传。 | 同名 1 条 |

对类型变更的兼容建议：需要识别这类业务变化时，当前租户应匹配 `update_task_other_property` + `raw_message.ext.field_uuid=field007`，再看 `raw_message.old_value/new_value` 的类型 UUID。不能用「是否收到状态事件」替代类型判定。父项事件则匹配 `update_parent` + `field014`，用 `ext.additions/deletions` 判断增删，用于和普通关联分开。随后缩窄订阅，仅保留两个有差异的键和「更改工作项标题」正对照，再做反向变更；URL 测试应答正常，但未收到标题对照的业务报文，因此这轮不能用来判断单独勾选其中一个订阅键时的投递行为。

[官方旧截图][old-options]还有 3 个当前租户表单和响应均未列出的选项：**转为子工作项、转为标准工作项、变更子工作项类型**。公开指南未给出它们的传统 Webhook `event_type`，不猜枚举。当前租户另有「Android缺陷」「iOS缺陷」「Web缺陷」等独立类型；需要一起订阅时应显式加入各自 UUID。

## 2. 重点业务场景怎么判定

以下类型和状态 UUID 是本次租户样本，**上线前要核对目标项目**；不是 ONES 全局常量。`m` 表示 `messages[]` 中一项，`r` 表示 `m.raw_message`。

| 场景 | 实收判定 | 建议通知目标 |
| --- | --- | --- |
| 缺陷创建 | `create_task` + `m.issue_type_uuid=4KUTv39e`（缺陷） | 配置的缺陷分诊人或群。若规则明确要求通知创建时负责人，可找 `r.ext.field_values[]` 中 `field_uuid=field004` 的 `new_value`。 |
| 缺陷修复完成 | 缺陷 + `update_task_status`；实测 `修复中 (QJKrNA5v) → 已修复 (MADjfxmm)` | 缺陷验证人或测试负责人。进入「修复中」不算修复完成。 |
| 缺陷重新打开 | 缺陷 + `update_task_status`；实测 `关闭 (FRH81hBf) → 重新打开 (X2qsJMWT)` | 负责复查或继续修复的人员。优先匹配目标 UUID；若目标工作流用「未开始」等共享状态表示重开，再约束源 UUID 为已关闭/已修复。 |
| 缺陷更换负责人 | 缺陷 + `update_task_assign`；实测 `r.ext.field_uuid=field004`，且 `r.old_value != r.new_value` | **新负责人 `r.new_value`**；它是 ONES 用户 UUID，不是显示名。新值无法解析时不选旧负责人、操作人或任意首个收件人。 |
| 需求创建 | `create_task` + `m.issue_type_uuid=JLc6NREx`（需求） | 配置的需求分诊人或群；如需按创建时负责人通知，取 `field004`。 |
| 需求进入测试 | 需求 + `update_task_status`；实测 `研发完成 (57Vwc4Mr) → 测试中 (KcSxXbqG)` | 测试负责人。业务项目若把交接节点命名为「测试提交」或「待测试」，用那个状态的 UUID；不要订阅所有需求状态变更来代替。 |
| 需求进入产品验收 | **未实收**。联调项目状态流程图没有该节点；从「测试通过」可走「已发布」。如果业务项目配置了验收节点，用 `update_task_status` + 实际产品验收目标状态 UUID，并补抓一次确认。 | 产品验收负责人；不能因为没有专门状态就把通知改发在测试通过或发布时。 |

联调需求实际走过 `待规划 → 方案设计中 → 方案评审通过 → 研发中 → 研发完成 → 测试中 → 测试通过`，六次迁移分别收到状态通知；缺陷实际走过 `未开始 → 修复中 → 已修复 → 关闭 → 重新打开`，四次也均有状态通知。测试负责人和产品验收负责人是业务角色，**既不默认等于工作项负责人，也不取状态报文的 `to_users`**：10 条状态样本的 `to_users` 都是 `[]`。如角色由自定义人员字段保存，需要先确定该项目的字段 UUID；状态事件只给本次变更，不带完整工作项。查询当前工作项只能得到当前快照，不能恢复过去的状态或当时的角色值；若要求按事件发生时的角色投递，需从事件时点的可靠数据来源获取，而非用之后的快照替代。[工作流产品手册][workflow] · [项目工作项类型工作流 API][workflow-api] · [工作项详情 API][issue-api]

## 3. 报文长什么样

### 公共包络和字段

| 路径 | 实收形态与用途 |
| --- | --- |
| `id`、`messages` | 顶层 `id` 是本次回执的标识；41 条实收业务请求各有一条 `messages[]`。实现仍遍历数组。只含 `id` 的测试/控制请求不产生业务事件。 |
| `m.event_type` / `m.event_name` | 程序匹配前者；后者是展示文案。官方状态样例是英文，本租户实收是中文。 |
| `m.task_uuid` / `m.issue_type_uuid` / `m.issue_type_name` | 工作项 UUID、类型 UUID、类型名。不要用 `task_uuid` 给所有后续操作去重；也不要按 `title` 或类型名分流。 |
| `m.title` / `m.desc` / `m.url` | 消息展示字段。需要纯工作项标题时，系统事件可参考 `r.object_name`，评论样本没有该字段；不要靠截取展示文案做路由。 |
| `r.team_uuid` / `r.ref_type` / `r.ref_id` | 仅当 `ref_type=project` 时从 `ref_id` 取项目 UUID。评论实收 `ref_type=task`，其 `ref_id == m.task_uuid`；类型变更的属性报文是 `batch_task`，批量形态的提醒是 `team`。需要按项目筛选时，用已确认的显式项目字段、已有索引或补查工作项。 |
| `r.subject_id` / `m.from_user` / `m.to_users` | `subject_type=user` 的样本中，`subject_id == from_user.uuid`。`from_user` 是 `{uuid,name}`；非空的 `to_users` 是 `[{uuid,name}]`，不是字符串数组；含义是 ONES 的通知名单，不是固定的业务角色字段。 |
| `r.uuid` / `r.send_time` | 41 条实收样本中，`r.uuid` 和顶层 `id` 各自唯一、两者不相等；`send_time` 实收为 Unix **微秒**整数，不是毫秒。该观察不保证跨监听器或重放维持相同 ID。 |

### 首轮十种实收结构

| `event_type` | 样本中的差异字段 |
| --- | --- |
| `create_task` | `r.action=add`，`r.ext.field_values[]` 是创建时列出的字段条目，条目含 `field_uuid`、`field_name`、`field_type`、`old_value`、`new_value`。在两个样本中均有 `field001`（标题）、`field004`（负责人）、`field007`（类型），但数组顺序不同、未见 `field005`（具体状态），`field006`（所属项目）的 `new_value` 为空。优先用 `m.issue_type_uuid` 和 `r.ref_id`，不要将该数组当作完整快照。 |
| `update_task_status` | `field005` / `field_type=12`；`r.ext.old_option` / `new_option` 是 `{uuid,name}`，UUID 与 `r.old_value` / `new_value` 一致。**同名的 `r.ext.old_value` / `new_value` 在状态样本是空串**，不能用于迁移判定。 |
| `update_task_assign` | `field004` / `field_type=8`；人 → 人样本中，`r.old_value` / `r.new_value`、`r.ext.old_value` / `new_value`、对应 `*_option.uuid` 三组相符。`to_users[0].uuid` 在该样本恰是新负责人，但应匹配变更值。未实测空 → 人或人 → 空。 |
| `update_task_watcher` | `field008` / `field_type=13`；用 `r.ext.old_multi_option[]` / `new_multi_option[]` 中的 `{uuid,name}` 判定增减；不是从字符串 `new_value` 拆分。一次改派在样本里额外发了独立的关注者更新，通知改派只匹配 `update_task_assign`，避免双发。 |
| `update_task_priority` | `field012` / `field_type=1`；实测「普通 → 最高」，选项 UUID 在 `r.old_value` / `new_value`，显示名在 `r.ext.*_option.name`。 |
| `update_task_title` | `field001` / `field_type=2`；`r.old_value` / `new_value` 为旧、新标题字符串。 |
| `update_task_description` | `field002` / `field_type=2`；实测空 → 文本是 `r.action=add`，`r.new_value` 为新描述，`r.old_value` 缺省。不要用 `r.action=update` 作为通用必备条件，也不要假定所有富文本都与纯文本样本同形。 |
| `update_task_other_property` | 实测缺陷「是否线上缺陷」为 `field031` / `field_type=1`；空 → 否是 `r.action=add`，`r.new_value` 是选项 UUID，`r.ext.new_option` 是 `{uuid,name}`。同一 `event_type` 包含不同属性，按目标 `field_uuid` 分流，不把单选形态套给所有自定义字段。 |
| `set_task_deadline` | `field013` / `field_type=5`；实测首次赋值 `r.action=add`，`r.new_value` 是 Unix **秒**的数字字符串（与 `send_time` 的微秒不同）；不要丢掉时区语义后再解释日期。 |
| `update_task_message` | 实测 `r.type=discussion`；评论正文在 `r.text`，`r.ext` 带 `message_status`、`rich_comment_uuid`、`update_time`；样本没有 `r.action` 或 `r.object_type`，也不是字段变更。 |

### 第二轮新增结构

| `event_type` | 实收差异 |
| --- | --- |
| `related_plan_case` / `related_test_case` | `r.ext` 是**数组**，不是字段变更对象；条目有 `case_uuid`、`case_name`、`library_uuid`、`module_uuid`、`plan_uuid`。执行结果样本的 `plan_uuid` 非空，用例库原用例样本为空。 |
| `task_related_testcase_plan` | `r.ext` 是对象，含 `plan_uuid`、`plan_name`，不带用例条目。 |
| `update_parent` / `update_task_related_task` | 都可从 `r.ext.additions` / `deletions` 读取 `{uuid,name}` 边变化，但前者为 `r.object_attr=hierarchy_field`（`field014`），后者为 `related_task_v2`。普通关联一次可能双端各发一条，不应用整条报文 ID 做双端合并。 |
| `update_task_access_manhour` / `update_task_remaining_manhour` / `update_task_record_manhour` | 预估 `field018`、剩余 `field020` 的 `r.ext` 为对象；登记工时 `r.object_attr=manhours`，`r.ext` 是数组，内有 `field019`、成员及其工时汇总。样本中 `r.new_value` 是数字字符串，页面 `1 小时` 对应 `100000`。预估或登记触发的剩余工时与直接修改的 `event_type` 相同，不要当作同一条报文。 |
| `update_task_sprint` | `field011`，`r.new_value` 为迭代 UUID，`r.ext.new_option` 提供展示值。 |
| `task_related_wiki_page` / `upload_task_file` | 样本中 `r.ext.additions` 是 `{uuid,name}` 数组；按事件类型区分 Wiki 页面和文件。 |
| `task_notice` | `r.object_attr=task_notice`，`r.action=after`；`r.ext.field_uuid=field010`、`distance_time.minute=2`。两条均指向同一测试项，`is_batch_message` 分别是 `false`、`true`。后者的 `ref_type=team`，`r.ext.tasks[]` 条目有 `project_uuid`；若只需通知一次，不要简单按两个不同顶层 `id` 各投一次。 |

**状态通知报文节选（脱敏，省略未参与规则的字段）**：

```json
{
  "id": "delivery-example",
  "messages": [{
    "event_type": "update_task_status",
    "event_name": "更新工作项状态",
    "task_uuid": "task-example",
    "issue_type_uuid": "JLc6NREx",
    "issue_type_name": "需求",
    "to_users": [],
    "raw_message": {
      "uuid": "message-example",
      "ref_type": "project",
      "ref_id": "project-example",
      "subject_type": "user",
      "subject_id": "actor-example",
      "old_value": "57Vwc4Mr",
      "new_value": "KcSxXbqG",
      "ext": {
        "field_uuid": "field005", "field_type": 12,
        "old_value": "", "new_value": "",
        "old_option": {"uuid": "57Vwc4Mr", "name": "研发完成"},
        "new_option": {"uuid": "KcSxXbqG", "name": "测试中"}
      }
    }
  }]
}
```

## 4. 如何接入现有通知网关

1. **ONES → 内网接收助手：** 按[官方 Webhook 指南][webhook]接收 HTTP POST；验证并接收后用纯文本原样返回顶层 `id`，不加 JSON 引号。只含 `id` 的包同样应答，不转发。本次 ONES 表单的「测试」成功送达一个只含 `id` 的请求；另收到一个相同形态的控制请求，未独立核验自然心跳周期或重试策略。官方记载无通知时约每 5 分钟发心跳，未在 5 秒内应答会重发、最多重发 3 次，无应答 30 分钟则需手动重新启用。公网仅用于短时采样；生产接收沿用现有内网部署。此次同一主机的实验 HTTP 80 端口通过测试，另一高位端口失败，但已有监听器的不同高位端口测试通过，不足以推出端口限制。
2. **接收助手做结构化转换：** 每条 `messages[]` 上报一个事件，保留 `kind=m.event_type`，用 `issue_type_uuid`、项目 UUID、状态 UUID 或负责人 ID 承载规则条件。用 `r.subject_id` 作 `actor`（实测 `subject_type=user`），把 `r.send_time` 从微秒转成 ISO 8601。单一上报链路可用 ONES 顶层 `id` 作为该请求的重试关联；若支持多条消息，使用稳定的 `id` 与消息 UUID 组合（或经过确认的稳定序号）。多监听器可能重叠，避免把样本中 `r.uuid` 的唯一性误当为跨监听器去重保证。只有工作项 UUID 不够做去重。
3. **网关按规则投递：** 沿用[通用入站指南](adapters/inbound-webhook.md)的 `type=ones.notification`，映射 `data.kind` 并按需增加 `data.issue_type_uuid`、`data.project_uuid`、`data.status_from_uuid`、`data.status_to_uuid` 和 `data.recipients`。类型、状态和通知目标要分别配置。只想通知改派时，要筛选 `data.kind=update_task_assign`，不对同一操作附带的关注者事件再发改派通知。网关要求映射路径存在，且不接受空字符串、`null` 或对象数组：可以让接收助手为非状态事件也提供 `status_from_uuid` / `status_to_uuid`，用保留值 `not_applicable` 表示不适用；缺少动态人员时统一输出 `recipients: []`。若要沿用 ONES 的现成名单，先提取 `m.to_users[].uuid`；测试/验收通知则使用对应的业务角色配置。
4. **上线验收：** 以业务项目的实际类型/状态 UUID 和角色来源配置规则。先用网关「规则模拟」验证：缺陷创建不命中需求创建；修复中不命中已修复；同目标的非重开迁移不误报；离开测试/验收不通知该角色；改派只发给新负责人；缺少收件人或收到控制包不默认发群。上线前仍需补录目标项目「进入产品验收」一条真实样本、确认该项目的测试与产品角色来源。若业务没有可订阅状态而只改变自定义属性，按 `update_task_other_property` 与实际 `field_uuid` 重做样本和规则。

## 5. 证据、限制与现场状态

- **官方定义**：[Webhook 用户指南][webhook]（协议、旧事件截图、状态报文示例）、[旧监听器配置截图][old-options]、[私有部署功能开关][deployment]。旧 API 文档的废弃提示不等于外部通知监听器下线；未找到完整的历史版本支持矩阵。不要把插件事件的 `data.eventType` 当成这里的 `messages[].event_type`。
- **当前租户**：24 个复选框和 `issue_field_list` 响应逐一相符。两轮分别收录 20、21 条合成工作项消息；第二轮先以标题变更作业务正对照。所属产品没有可选记录，未执行真实变更；未验证真实网关投递、跨项目差异、跨版本行为和重复投递保证。
- **现场状态**：本次监听器「NGWH1216 临时采样（勿启用）」已禁用，临时公网接收已停止；原监听器仍启用且未改配置。保留联调记录 `WLSQ-13` 至 `WLSQ-16`、合成附件、工时、测试关系、联调缺陷本地布局的「所属产品」字段和仅匹配 `WLSQ-16` 的站内提醒规则；没有删除任何记录，也没有修改团队级布局或工作流。本文不含账号凭据、回调地址或用户 UUID 实值。

[webhook]: https://developer.ones.cn/zh-CN/docs/api/webhook/
[old-options]: https://developer.ones.cn/zh-CN/assets/images/event-bc7c934c61dbbaf6316d45b55cfed477.png
[deployment]: https://opsdoc.ones.cn/docs/configure/features/open-webhook/
[workflow]: https://docs.ones.com/on-premises/7.89/product-manual/ones-project/issues/issue-status-and-workflow/
[workflow-api]: https://docs.ones.com/developer/openapi/api/get-project-issue-type-workflow/
[issue-api]: https://docs.ones.com/developer/openapi/api/03-get-a-issue-details/
[plugin]: https://developer.ones.cn/zh-CN/docs/abilities/events/
[test-plan]: https://docs.ones.cn/ones-project/test-management/create-and-run-test-plans/
[issue-layout]: https://docs.ones.cn/ones-project/issues/issue-layout/details-page-configuration/
[reminder]: https://docs.ones.cn/ones-project/issues/issue-reminder/
[worklog]: https://docs.ones.cn/ones-project/worklog-management/worklog-settings/
[issue-links]: https://docs.ones.cn/ones-project/issues/issue-links/
[product]: https://docs.ones.com/ones-project/other-practices/product-management/
