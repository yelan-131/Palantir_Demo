---
name: low-code-publish-form-to-menu
description: "在用户明确需要旧表单入口时，核对目标应用并发布、挂载标准表单。通用页面使用页面发布和菜单工具。"
compatibility: 需要连接 ManuFoundry，并由平台提供有权使用的业务工具。
metadata:
  version: "1.2.0"
  manufoundry-registry-id: "low_code.publish_form_to_menu"
---

# 发布兼容的旧表单入口

1. 需要交付通用页面时，按通用页面技能通过 `menus.create_entry` 挂载已发布的 `page_code`。保留旧表单入口时，先用 `platform.application_settings.query` 核对用户指定的应用，未指定时核对当前应用的真实 ID 和状态。用 `platform.form_settings.query` 核对表单 ID 及相关应用，再核对目标分组或根菜单。应用或菜单位置无法确定时，请用户选定。
2. 根据用户要求、查询结果和 `confirmedExecution` 中的回执选择工具。用户要求单独确认发布时，对草稿用 `forms.preview_publish` 检查，再用 `forms.publish` 准备发布卡。已发布表单可通过 `menus.create_entry` 提交真实 `form_id`、应用 ID 和菜单名称。已完成的保存或发布直接复用对应回执。若用户希望一次确认兼容入口的发布和挂载，可用 `forms.publish_to_menu`。用 `platform.tools.describe` 查看工具参数，再用 `platform.tools.invoke` 执行。
3. 用户确认后，以实际回执报告是否发布和挂载。需要验证入口时，从目标应用菜单打开并核对页面。如果当前入口只有空白画布，可用通用页面技能检查列表、数据源和新增操作。变更入口目标仍需单独确认。

## 使用示例

> 保留整改跟踪表的旧表单入口，把它挂到生产巡检应用的根菜单。
