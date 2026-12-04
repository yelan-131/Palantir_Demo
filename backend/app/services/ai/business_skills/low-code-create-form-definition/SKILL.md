---
name: low-code-create-form-definition
description: "根据应用和页面上下文定位业务表单，为新建或调整表单规划字段、填写规则和布局，生成可复核的草稿。登记入口、业务列表和看板使用通用页面技能。"
compatibility: 需要连接 ManuFoundry，并由平台提供有权使用的业务工具。
metadata:
  version: "1.3.0"
  manufoundry-registry-id: "low_code.create_form_definition"
---

# 生成与调整表单草稿

适用：用户要求配置业务数据表单的字段、填写规则，或继续调整当前表单设计器草稿。搭建面向用户的登记入口、业务列表、台账或看板时，使用通用页面技能组合组件。纯咨询直接回答。

## 定位与选择工具

根据用户请求和当前状态选择本次需要做的动作。用 `platform.tools.describe` 加载实际可用的工具定义，再用 `platform.tools.invoke` 执行。定位「当前」「这里」「这张表」时，查看 `applicationName`、`designerContext`、`componentPageContext` 和路由。用户明确指定的应用优先。用 `platform.application_settings.query` 核对应用，可按 `application_id` 和 `form_name` 查表单或按已知 ID、编码精确查询。通用页面可核对数据源。匹配明确时复用。存在影响操作对象的歧义时，请用户一次选定。独立表单在租户范围内查重。

如果需要切换视角，用 `ui.open_application` 或 `ui.open_page`。等待浏览器完成回执，以返回的应用、页名和路由为准。当前页面满足需求时，可直接操作。导航失败时根据回执查找目标或说明原因。

## 操作表单设计器

- 需要新建且当前没有可继续使用的草稿时，用 `ui.form_designer` 的 `open_draft` 传入名称、编码和可选归属应用。应用内草稿使用核实过的 `draft.application_id`，租户级独立草稿省略该参数。收到空白画布的 `ready` 回执后，用返回的 `draft_id` 定位草稿。已有当前草稿时直接使用它的 `draft_id`。
- 逐个添加字段时，一次调用 `add_field` 传一个字段和 `auto_review: false`。等真实回执确认字段已添加和选中，再根据回执中的字段与当前目标选择下一次调用。字段已存在时复用。引用或计算规则需要的字段先确认已存在。保留已有字段、编码和规则，仅提交需要的变化。
- 按业务含义选择字段类型，例如 `code` 自动编号、`enum` 选择、`attachment` 附件、`boolean` 是非、`decimal` 金额。参数以当前工具定义为准。规则超出能力时，把缺项说明给用户复核。
- 需要配置布局时，用 `inspect_layout` 读取控件 ID、父级和位置，再用 `configure_layout` 提交操作。`add` 支持 `container`、`two-columns`、`tabs`、`divider`。`update` 按 `control_id` 修改，`move` 按 `control_id` 或唯一 `field_name` 移动。新增父控件后即可引用实际 ID。`unplaced_fields` 提供可放入的字段。`slot_id` 可用容器的 `body`、多列从 `0` 开始的字符串列号或页签 ID。省略 `parent_id` 表示顶层，`before_id` 指定同一位置中的顺序。删除列或页签前先移出其中的控件。
- 需要提交整份模板时，可使用 `draft_new`。调整多个已有字段时可使用 `configure_fields`。逐个添加新字段时使用单独的 `add_field` 调用。
- 草稿符合用户要求且需要复核时，用 `review` 打开复核卡。用户可通过「确认创建草稿」保存。打开设计器、编辑本地草稿和打开复核无需事先确认。用户只要求留在编辑状态时，按真实回执说明已应用的变化。执行失败时根据回执说明已完成的部分和失败原因。权限拒绝时结束该操作。

收到保存后的 `confirmedExecution` 回执时，使用其中的真实表单 ID，按原请求和当前状态挑选仍需调用的工具。用户提出的后续目标决定是否要核对字段、切换到业务页、配置通用页面或准备发布。保存回执已确认创建完成，沿用该表单；对外发布和菜单挂载等新的写入仍需确认。如果原请求已完成，直接报告实际结果。

无网页连接时，可用 `forms.create_form_definition` 准备保存草稿的确认卡，应用内建表传 `form.application_id`。交付应用入口时可使用通用页面工具和 `menus.create_entry`。表单发布使用 `forms.preview_publish` 和 `forms.publish` 或原设计器。已有表单入口也可使用 `forms.publish_to_menu`。执行后核对实际回执。

回复说明实际目标表单、归属应用、草稿状态和需复核的默认值。应用内草稿保存后以真实绑定回执为准，租户级表单说明未绑定应用。需要交付入口时说明其发布和挂载状态，关联应用的表单草稿与应用菜单入口分别以各自回执为准。

## 使用示例

> 在当前应用建一张物料档案表，包含物料编码、名称和计量单位。

如果还没有目标草稿，可以打开空白草稿。每次只提交一个字段，按设计器回执判断仍缺哪些字段。确认全部加入后，可打开复核卡。对已打开的同一草稿发起追加请求时，沿用当前草稿和已有字段。
