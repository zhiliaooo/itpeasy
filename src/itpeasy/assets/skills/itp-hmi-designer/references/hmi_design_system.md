# 工业 HMI 视觉与布局设计规范（ITP 专用）

## 1. 常用汇川屏幕分辨率
- **15 寸 / 10 寸标屏（如 IT7150E）**：`1024 × 768`（默认）
- **7 寸宽屏（如 IT7070E）**：`800 × 480`
- **10 寸宽屏（如 IT7100E）**：`1024 × 600`

## 2. 推荐三段式信息架构（以 `1024 × 768` 为例）
- **顶部状态栏**（高度 `56px`，`y=0..56`）：
  - 左侧：主标题（如“分切机主控监控”，`variant: "header_bar"`）
  - 中右：设备运行状态徽章（`badge_success` / `badge_danger`）
  - 最右：系统时间（`type: "datetime"`, `variant: "header_bar"`）
- **主体内容区**（`y=68..692`）：
  - 2 列或 3 列等宽 `card` 卡片布局，左右边距 `16px`，列间距 `16px`。
  - 每张卡片内顶部放标题（`variant: "title"`）+ 细分隔线（`type: "line"`），下方以「左侧标签 `text` + 右侧数值 `number_field`」成行对齐，行高 `44~48px`。
- **底部操作栏**（高度 `64px`，`y=704..768`）：
  - 左侧放主控操作（启动 `success`、停止 `danger`、复位 `warning`），右侧放画面导航按钮（`primary` / `default`）。

## 3. 工业色彩语义（严禁混用）
- **绿色 (`success`)**：运行中 / 正常 / 启动
- **红色 (`danger`)**：故障 / 急停 / 停止
- **琥珀黄 (`warning`)**：警告 / 复位 / 暂停
- **主蓝 (`primary`)**：主操作 / 当前选中页面 / 关键 KPI
- **浅蓝灰背景 (`industrial_light_blue`)**：车间强光环境下高对比度首选；暗室/集控室可选 `dark_scada`。

## 4. 控件选型速查（Canonical DSL `type`）
| 用途 | `type` | 说明 |
| :--- | :--- | :--- |
| 背景卡片/顶部栏 | `card` | 支持 `bg_color` / `border_color` / `border_radius` |
| 标题/字段名/徽章 | `text` | 支持 `variant`: `title` / `subtitle` / `kpi` / `badge_success` / `badge_danger`；需要水平内边距时可设 `padding_x`/`padding_left`/`padding_right`（省略且无边框圆角时保持单控件）；圆角/带边框 `text`（如 `badge_success`）会自动降级为底层 `RectItem` + 透明 `TextField` 实现真圆角/边框 |
| 数值显示/设定 | `number_field` | 对应 `NumberIOField`，支持 `decimals`、`max_length`、`align`；可选 `padding_x`/`padding_left`/`padding_right`（无要求或居中时省略保持单控件） |
| 文本输入/配方名 | `string_field` | 对应 `StringIOField`，可选 `padding_x`/`padding_left`/`padding_right`（无要求或居中时省略保持单控件） |
| 操作/导航按钮 | `button` | 支持 `variant`: `primary` / `success` / `warning` / `danger` / `default` |
| PLC 位开关/指示灯 | `bit_button` / `bit_indicator` | 已内置标准双态模板 |
| 进度与液位/张力条 | `progress_bar` / `bar` | `progress_bar` 支持 `fill_color` / `value` / `min_value` / `max_value` / `text_visible` / `orientation`（`horizontal`/`vertical`）/ `inverted` / `format` / `show_decimal` 与 `variant`（`primary`/`success`/`warning`/`danger`） |
| 分隔线/图形 | `line` / `rect` / `ellipse` | 纯几何图形；支持 `border_style`（`none`/`solid`/`dashed`/`dotted`/`dash_dot`/`dash_dot_dot`），`line` 推荐传 `x`/`y`/`x2`/`y2`（也兼容细盒式 `width`/`height`） |
| 系统时钟 | `datetime` | 对应 `DateTimeField`；支持 `show_date`/`show_time`/`show_weekday`（可只显示日期或时间）与 `date_format`/`time_format`，需要水平内边距时支持 `padding_x`/`padding_left`/`padding_right` |
