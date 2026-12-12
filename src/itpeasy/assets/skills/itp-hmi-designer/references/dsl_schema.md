# Canonical HMI DSL v1.0 完整字段与全控件参考手册

> 面向所有外部 AI 客户端的唯一权威字段规范——**无需查阅源码，严格照此编写 JSON 即可一次通过校验与编译**。

## 1. 最核心规则（必读，避免 90% 字段错误）

- **位置与尺寸必须写在控件对象顶层**：`x`、`y`、`width`、`height`（单位 px；`line` 推荐 `x`、`y`、`x2`、`y2`）。
- **严禁使用以下错误键名**（校验器/解析器会直接报错拒绝）：
  - ❌ `kind` → ✅ `type`
  - ❌ `left` / `top` / `w` / `h` / `pos` / `rect` / `bounds` / `geometry` → ✅ 顶层 `x` / `y` / `width` / `height`
  - ❌ `label` / `content` / `caption` → ✅ `text`
  - ❌ `background` / `background_color` → ✅ `bg_color`；❌ `text_color` / `fg_color` → ✅ `color`
  - ❌ `radius` / `corner_radius` → ✅ `border_radius`；❌ `stroke_color`/`stroke_width` → ✅ `border_color`/`border_width`
  - ❌ `font_weight` → ✅ `bold`（布尔值）；❌ `text_align` → ✅ `align`（`left`/`center`/`right`）
- **Z-order 渲染顺序**：`widgets[]` 靠前的在底层、靠后的在顶层——**必须先放 `card`/`rect` 背景，再放内部的 `text`、输入框与按钮**。
- **`extra` 仅用于高级原生 Qt 属性**：绝对不要把 `x`/`y`/`width`/`height`/`text`/`font_size`/`color` 塞进 `extra`。

## 2. 单页 `ScreenSpec` 完整黄金样例

```json
{
  "dsl_version": "1.0",
  "screen_name": "主监控画面",
  "screen_key": "main_monitor",
  "canvas": {
    "width": 1024,
    "height": 768
  },
  "bg_color": "#E9EDF3",
  "theme": "industrial_light_blue",
  "widgets": [
    {
      "type": "card",
      "name": "hdr_bg",
      "x": 0,
      "y": 0,
      "width": 1024,
      "height": 56,
      "variant": "header_bar"
    },
    {
      "type": "text",
      "name": "hdr_title",
      "x": 20,
      "y": 10,
      "width": 320,
      "height": 36,
      "text": "分切机主控监控",
      "font_size": 20,
      "bold": true,
      "color": "#FFFFFF",
      "bg_color": "transparent",
      "align": "left"
    },
    {
      "type": "datetime",
      "name": "hdr_clock",
      "x": 808,
      "y": 10,
      "width": 200,
      "height": 36,
      "variant": "header_bar",
      "show_date": true,
      "show_time": true,
      "show_weekday": false,
      "align": "right",
      "font_size": 13
    },
    {
      "type": "card",
      "name": "card_status",
      "x": 16,
      "y": 72,
      "width": 480,
      "height": 220,
      "bg_color": "#FFFFFF",
      "border_color": "#D7DEE8",
      "border_width": 1,
      "border_radius": 10
    },
    {
      "type": "text",
      "name": "lbl_title",
      "x": 32,
      "y": 84,
      "width": 220,
      "height": 32,
      "text": "当前线速度",
      "font_size": 16,
      "bold": true,
      "color": "#16283C",
      "bg_color": "transparent",
      "align": "left"
    },
    {
      "type": "line",
      "name": "sep_header",
      "x": 32,
      "y": 124,
      "x2": 480,
      "y2": 124,
      "border_color": "#D7DEE8",
      "border_width": 1,
      "border_style": "solid"
    },
    {
      "type": "number_field",
      "name": "num_speed_set",
      "x": 160,
      "y": 150,
      "width": 140,
      "height": 40,
      "text": "320.0",
      "decimals": 1,
      "max_length": 6,
      "align": "right",
      "font_size": 15,
      "color": "#16283C",
      "bg_color": "#FBFDFF",
      "border_color": "#CFE0EC",
      "border_width": 1,
      "border_radius": 6
    },
    {
      "type": "progress_bar",
      "name": "pb_tension",
      "x": 32,
      "y": 260,
      "width": 260,
      "height": 28,
      "variant": "primary",
      "min_value": 0,
      "max_value": 100,
      "value": 68,
      "fill_color": "#0F6A80",
      "text_visible": true,
      "orientation": "horizontal",
      "border_radius": 6
    },
    {
      "type": "button",
      "name": "btn_start",
      "x": 32,
      "y": 680,
      "width": 140,
      "height": 48,
      "text": "启动运行",
      "variant": "primary",
      "font_size": 14,
      "bold": true,
      "border_radius": 8
    }
  ]
}
```

## 3. 多页 `ProjectSpec` 顶层结构

- `project_name`（string）、`theme`（`industrial_light_blue` | `dark_scada` | `clean_gray`）、`canvas`（`{"width": 1024, "height": 768}`）、`start_screen`（`screen_key`）。新建工程时 `project_name` 同时用于输出 `.hmiproj` 文件名、元数据 `Name` 与 `projectInfo.xml`（可用 `itp_hmiproj_rebuild` 的 `project_name` 参数覆盖）。
- 设备型号（仅离线 `.hmiproj` 文件轨支持）：`device_model`（厂商目录型号名，如 `"IT7150E"`）、`device_type`（ITP `DeviceType` 整数，显式指定时优先级最高）、`is_rotate`（布尔，竖屏）。**`DeviceType` 按型号区分，不能仅凭分辨率推断**；未注册型号模板时必须显式传 `device_type`，或先调用 `itp_register_device_template` 注册该型号的空白工程。
- 5 类画面集合：`screens[]`（普通画面）、`templates[]`（公共模板，通过普通画面的 `templates: ["<key>"]` 引用）、`popups[]`（弹窗，通常较小如 `480×260`）、`screen_in_screens[]`（画中画）、`keyboards[]`（自定义键盘）
- 画面内组合：`groups: [{"name": "grp_1", "children": ["widget_a", "widget_b"]}]`（仅文件轨和剪贴板新建整页支持）
- 工业工程数据表（仅离线 `.hmiproj` 文件轨支持）：
  - `connections[]`：全部 **18 个原厂验证 PLC 驱动**（汇川 `h5u`/`easy`/`am600`/`h3u`/`h2u`/`h5u_qlink`/`h5u_qlink_tcp`、`modbus_tcp`/`modbus_rtu`/`modbus`、西门子 `s7_1200`/`s7_1500`/`s7_200_smart`、欧姆龙 `omron_fins`、三菱 `fx3u`/`fx5u`/`fx5u_ascii`/`melsec_q`/`melsec_q_ascii`）
  - `tags[]`：变量表（`Bit`/`Int8`/`UInt8`/`Word`/`Int16`/`UInt16`/`Int32`/`UInt32`/`Float`/`Double`/`String`），**严格按驱动校验寄存器地址**：
    - `name` 支持短名/全名互查：PLC 导入的全局变量常存为 `Application.HMI.<短名>`，传短名按 `.` 后缀匹配（大小写不敏感），返回/更新都落到完整名，避免重复建行。
    - `group`（可选）：`TagList` 组名（如 `"标签变量组_301"`）或正整数 `TagList.Id`。更新已有变量时省略 `group` 会保留原 `GroupId`；新变量省略时使用项目默认组并记录 note；组不存在时降级到默认组。
    - Modbus TCP/RTU：必须写 `0x N` / `1x N`（Bit）、`3x N[.b]` / `4x N[.b]` / `5x N` / `6x N`（禁止写 `40001`）
    - 汇川 H5U / Easy / H3u / H2u：`D N` / `R N` / `M N` / `X N` / `Y N`（Easy/H5U 八进制 X/Y 传 `address_base: 8`）
    - 汇川 AM600：`MW N` / `MD N` / `MX byte.bit` / `QX byte.bit` / `IX byte.bit`
    - 西门子 S7-1200 / S7-200 SMART：`DB1.DBW0` / `DB1.DBD0` / `DB1.DBX0.0` / `MW 0` / `VD 0` / `M 0.0`
    - 欧姆龙 FINS TCP：`D 100` / `W 10` / `CIO 0.0`；三菱 FX3U/FX5U/MelSec-Q：`D 100` / `M 0` / `X 0` / `CV2 200`
    - 禁止对只读输入区（`1x`/`3x`/`X`/`I`）做写操作或 `command`/`setpoint` 绑定；支持用 `itp_import_point_table` 直接导入 CSV/TSV/JSON 点表。
  - `alarm_classes[]`：定制内置报警类（`Errors` / `Warnings` / `System`）的 `display_name`、`acknowledgment`、4 态配色（`c_color`/`cd_color`/`ca_color`/`cda_color`）与 3 态文案（`c_text`/`d_text`/`a_text`），并自动同步 `i18n`
  - `alarms[]`：报警表（`kind: "discrete" | "analog"`、`text`、`tag`、`alarm_class: "Errors" | "Warnings" | "System"`；模拟量支持常量 `limit` 或动态变量 `limit_tag` 互斥；离散量配合外部 PLC 触发变量支持 `hmi_ack_tag`/`hmi_ack_bit` 与 `plc_ack_tag`/`plc_ack_bit`）
  - `images[]`：自定义图片资产（`[{"name": "logo.png", "path": "..."}]` 或 `base64`），离线重建自动写入 `<out_dir>/images/`；控件 `extra.pixmapName` / `extra.iconName` 也可直接传本地图片路径自动入库。
  - 控件顶层写 `tag: "<TagName>"` 与 `visibility: {"tag": "<TagName>", "min": 1, "max": 1, "inverted": false}` 时，离线重建自动解析为真实 `tagId` 并写入 `WidgetItemAnimation`。
- 高级白盒快捷 `extra` 字段与高频控件属性：
  - `bit_indicator` / `word_indicator` / `bit_button` / `word_button`：`extra.states = [{"value": 0, "text": "停止", "bg_color": "#64748B", "color": "#FFFFFF"}, {"value": 1, "text": "运行", "bg_color": "#22C55E", "color": "#FFFFFF"}]` 自动编码原生多态 `statusData`
  - `rect` / `card`：`extra.state_colors = [{"value": 0, "bg_color": "#64748B"}, {"value": 1, "bg_color": "#22C55E"}]` + `extra.state_tag: "<TagName>"` 自动编码原生 `appData`
  - `number_field`：设 `decimals: 0` 时自动清理默认 `.00` 掩码为纯整数位；`extra.number_format: "hex"` 自动设为 16 进制显示（`showMode=0`, `0000`）
  - `alarm_bar`：支持 `bg_color`/`color`/`font_size`/`bold` 与 `extra.move_speed`/`move_direction`（`right_to_left`|`left_to_right`）/`text_mode`/`auto_hide`，离线重建自动同步全局 `qss` 表的 `#AlarmBarFrame`
  - `timer`：支持 `extra.interval_ms`（毫秒正整数）与 `extra.single_shot`（bool）
  - `trend_view` / `slider`：支持 `bg_color`/`color`/`fill_color` 及 `extra.dark_mode`/`transparent_bg`/`axis_color`/`x_mode`（`time`|`points`|`constant`）/`x_min`/`point_amount`/`show_ruler`/`show_table`/`left_y_min`/`left_y_max`
  - `pie_chart`：`extra.pie_channels = [{"name": "A线", "tag": "ProdA", "color": "#3B82F6"}, {"name": "B线", "tag": "ProdB", "color": "#22C55E"}]` 自动编码 `pieData`
  - `xy_curve`：`extra.xy_channels = [{"x_tag": "PosX", "y_tag": "PosY", "control_tag": "Ctrl", "sample_points": 20, "x_min": 0, "x_max": 100, "y_min": 0, "y_max": 100, "color": "#3B82F6"}]` 自动编码 `xyChannelData` + `channelNumber`
  - `dyn_curve`：`extra.dyn_segments = [[0, 0, 100, 100, 1]]` 自动编码 `dynCurveData`
  - `tag_monitor_view`：`extra.monitor_items = [{"tag": "RunFlag", "description": "运行状态", "off_label": "停止", "on_label": "运行"}]` 自动编码 `tagMonitorData`
  - `alarm_view` / `operation_record_view`：`extra.column_widths = [80, 160, 260, 120]` 自动编码 `columnWidths`

## 4. 全部 15 类核心实测 DSL 控件速查

| `type` | 底层 Qt 类 | 默认尺寸 | 专属/核心字段 | 可用 `variant` | 关键注意事项 |
| :--- | :--- | :---: | :--- | :--- | :--- |
| `text` | `TextField` | 120×36 | `text`, `variant`, `align`, `font_size`, `bold`, `color`, `bg_color`, `border_color`, `border_width`, `border_style`, `border_radius`, `padding_x`, `padding_left`, `padding_right`, `qss`, `events` | `default`, `header_bar`, `title`, `subtitle`, `kpi`, `muted`, `badge_success`, `badge_danger` | Text label / badge / KPI readout. Set `bg_color: 'transparent'` for clean labels over cards. Rounded/bordered `text` (or `badge_success`/`badge_danger`) automatically compiles to a backing `RectItem` + transparent `TextField` for crisp Qt4 rounded borders. Use `padding_x`/`padding_left`/`padding_right` only when explicit horizontal inset is needed. |
| `card` | `RectItem` | 280×160 | `variant`, `bg_color`, `border_color`, `border_width`, `border_style`, `border_radius` | `default`, `header_bar` | Background card or top header bar (`RectItem`). Does NOT display `text`—put separate `text`/control widgets AFTER the `card` in `widgets[]` so they render on top (Z-order). Supports solid/dashed/dotted `border_style` and pixel `border_radius`. |
| `rect` | `RectItem` | 160×100 | `variant`, `bg_color`, `border_color`, `border_width`, `border_style`, `border_radius` | `default` | Plain vector rectangle (`RectItem`) for dividers, status pills, or geometric panels. Does not render `text`. |
| `ellipse` | `EllipseItem` | 100×100 | `bg_color`, `border_color`, `border_width`, `border_style` | `default` | Circle (`width == height`) or ellipse (`EllipseItem`) for indicator dots or decorative rings. |
| `line` | `Line` | 200×2 | `x2`, `y2`, `color`, `border_color`, `border_width`, `border_style` | `default` | Straight separator/connector line (`Line`). Prefer explicit endpoints `x`, `y`, `x2`, `y2` (also accepts thin box `width`/`height`). Stroke color uses `border_color` (or `color`), thickness uses `border_width`, pattern uses `border_style` (`solid`/`dashed`/`dotted`/`dash_dot`/`dash_dot_dot`). |
| `button` | `Button` | 120×44 | `text`, `variant`, `align`, `font_size`, `bold`, `color`, `bg_color`, `border_color`, `border_width`, `border_style`, `border_radius`, `qss`, `navigate_to`, `target_screen_id`, `target_screen_name`, `nav_mode`, `open_popup`, `popup_x`, `popup_y`, `close_popup`, `close_all_popups`, `navigate_back`, `events` | `default`, `primary`, `success`, `warning`, `danger` | General push button (`Button`). Recommended touch target >= 88x44 (minimum 44x40). Supports screen navigation (`navigate_to`, `navigate_back`), popup control (`open_popup`, `close_popup: 'self'`, `close_all_popups: true`), and custom `events[]` (e.g. `set_bit`, `set_value`, `run_script`). |
| `bit_button` | `BitButton` | 64×48 | `text`, `variant`, `align`, `font_size`, `bold`, `color`, `bg_color`, `border_color`, `border_width`, `border_style`, `border_radius`, `qss`, `tag_id`, `navigate_to`, `target_screen_id`, `target_screen_name`, `nav_mode`, `events` | `default`, `primary`, `success`, `warning`, `danger` | PLC bit switch button (`BitButton`) with built-in OFF/ON dual-state template. Bind PLC bit via `tag_id`; when `navigate_to` is set, compiles to native built-in screen switch by default. |
| `word_button` | `WordButton` | 108×44 | `text`, `variant`, `align`, `font_size`, `bold`, `color`, `bg_color`, `border_color`, `border_width`, `border_style`, `border_radius`, `qss`, `tag_id`, `events` | `default`, `primary`, `success`, `warning`, `danger` | Multi-state PLC word button (`WordButton`). Bind PLC word tag via `tag_id`. |
| `number_field` | `NumberIOField` | 140×36 | `text`, `variant`, `align`, `font_size`, `bold`, `color`, `bg_color`, `border_color`, `border_width`, `border_style`, `border_radius`, `padding_x`, `padding_left`, `padding_right`, `qss`, `max_length`, `decimals`, `tag_id`, `events` | `default`, `kpi` | Numeric display / setpoint input (`NumberIOField`). Use `decimals` (decimal places), `max_length` (total characters), `align` (usually `'right'`), and optional `text` preview value (e.g. `'320.0'`). Omit `padding_*` unless explicit edge inset is required (keeps single-block compilation). |
| `string_field` | `StringIOField` | 180×36 | `text`, `variant`, `align`, `font_size`, `bold`, `color`, `bg_color`, `border_color`, `border_width`, `border_style`, `border_radius`, `padding_x`, `padding_left`, `padding_right`, `qss`, `max_length`, `tag_id`, `events` | `default` | String display / recipe-name input (`StringIOField`). Set `max_length`, `align`, and `tag_id`. |
| `bit_indicator` | `BitIndicator` | 48×48 | `tag_id` | `default` | PLC bit status indicator lamp (`BitIndicator`) with built-in OFF/ON states. Does not support QSS. |
| `word_indicator` | `WordIndicator` | 48×48 | `tag_id` | `default` | Multi-state PLC word indicator (`WordIndicator`). Does not support QSS. |
| `datetime` | `DateTimeField` | 196×36 | `variant`, `align`, `font_size`, `bold`, `color`, `bg_color`, `border_color`, `border_width`, `border_radius`, `padding_x`, `padding_left`, `padding_right`, `qss`, `show_date`, `show_time`, `show_weekday`, `date_format`, `time_format` | `default`, `header_bar` | System date/time readout (`DateTimeField`). Control visibility with `show_date`, `show_time`, `show_weekday`, and formats via `date_format` (e.g. `'yyyy-MM-dd'`) / `time_format` (e.g. `'hh:mm:ss'`). |
| `progress_bar` | `ProgressBarItem` | 200×36 | `variant`, `align`, `font_size`, `bold`, `color`, `bg_color`, `fill_color`, `border_color`, `border_width`, `border_radius`, `qss`, `value`, `min_value`, `max_value`, `text_visible`, `orientation`, `inverted`, `format`, `show_decimal`, `tag_id` | `default`, `primary`, `success`, `warning`, `danger` | Styled progress / load bar (`ProgressBarItem`, QProgressBar QSS). Set `value`, `min_value`, `max_value`, `fill_color`, `text_visible`, `orientation` (`'horizontal'`/`'vertical'`), `inverted`, `format` (e.g. `'%p%'`), and `show_decimal`. |
| `bar` | `Bar` | 80×180 | `value`, `min_value`, `max_value`, `orientation`, `tag_id` | `default` | Industrial tank/level bar graph with scale ticks (`Bar`). Defaults to vertical (`80x180`); does NOT support QSS (configure scale/colors via `extra` properties from `itp_widget_schema(kind='bar')`). |

### 15 类核心控件最小可用 JSON 示例

**`text`** (`TextField`):
```json
{
  "type": "text",
  "name": "lbl_title",
  "x": 32,
  "y": 84,
  "width": 220,
  "height": 32,
  "text": "当前线速度",
  "font_size": 16,
  "bold": true,
  "color": "#16283C",
  "bg_color": "transparent",
  "align": "left"
}
```
**`card`** (`RectItem`):
```json
{
  "type": "card",
  "name": "card_status",
  "x": 16,
  "y": 72,
  "width": 480,
  "height": 220,
  "bg_color": "#FFFFFF",
  "border_color": "#D7DEE8",
  "border_width": 1,
  "border_radius": 10
}
```
**`rect`** (`RectItem`):
```json
{
  "type": "rect",
  "name": "status_dot",
  "x": 660,
  "y": 24,
  "width": 12,
  "height": 12,
  "bg_color": "#4ADE80",
  "border_width": 0,
  "border_radius": 6
}
```
**`ellipse`** (`EllipseItem`):
```json
{
  "type": "ellipse",
  "name": "lamp_run",
  "x": 40,
  "y": 40,
  "width": 24,
  "height": 24,
  "bg_color": "#16A34A",
  "border_color": "#0F4C81",
  "border_width": 1
}
```
**`line`** (`Line`):
```json
{
  "type": "line",
  "name": "sep_header",
  "x": 32,
  "y": 124,
  "x2": 480,
  "y2": 124,
  "border_color": "#D7DEE8",
  "border_width": 1,
  "border_style": "solid"
}
```
**`button`** (`Button`):
```json
{
  "type": "button",
  "name": "btn_start",
  "x": 32,
  "y": 680,
  "width": 140,
  "height": 48,
  "text": "启动运行",
  "variant": "primary",
  "font_size": 14,
  "bold": true,
  "border_radius": 8
}
```
**`bit_button`** (`BitButton`):
```json
{
  "type": "bit_button",
  "name": "sw_enable",
  "x": 200,
  "y": 680,
  "width": 120,
  "height": 48,
  "text": "使能开关",
  "variant": "success",
  "tag_id": -1
}
```
**`word_button`** (`WordButton`):
```json
{
  "type": "word_button",
  "name": "btn_mode",
  "x": 340,
  "y": 680,
  "width": 120,
  "height": 48,
  "text": "模式切换",
  "variant": "default",
  "tag_id": -1
}
```
**`number_field`** (`NumberIOField`):
```json
{
  "type": "number_field",
  "name": "num_speed_set",
  "x": 160,
  "y": 150,
  "width": 140,
  "height": 40,
  "text": "320.0",
  "decimals": 1,
  "max_length": 6,
  "align": "right",
  "font_size": 15,
  "color": "#16283C",
  "bg_color": "#FBFDFF",
  "border_color": "#CFE0EC",
  "border_width": 1,
  "border_radius": 6
}
```
**`string_field`** (`StringIOField`):
```json
{
  "type": "string_field",
  "name": "str_recipe",
  "x": 160,
  "y": 200,
  "width": 200,
  "height": 40,
  "text": "CPP-258",
  "max_length": 24,
  "align": "left",
  "font_size": 14,
  "border_radius": 6
}
```
**`bit_indicator`** (`BitIndicator`):
```json
{
  "type": "bit_indicator",
  "name": "ind_plc_ok",
  "x": 740,
  "y": 140,
  "width": 36,
  "height": 36,
  "tag_id": -1
}
```
**`word_indicator`** (`WordIndicator`):
```json
{
  "type": "word_indicator",
  "name": "ind_alarm_lvl",
  "x": 800,
  "y": 140,
  "width": 48,
  "height": 48,
  "tag_id": -1
}
```
**`datetime`** (`DateTimeField`):
```json
{
  "type": "datetime",
  "name": "hdr_clock",
  "x": 808,
  "y": 10,
  "width": 200,
  "height": 36,
  "variant": "header_bar",
  "show_date": true,
  "show_time": true,
  "show_weekday": false,
  "align": "right",
  "font_size": 13
}
```
**`progress_bar`** (`ProgressBarItem`):
```json
{
  "type": "progress_bar",
  "name": "pb_tension",
  "x": 32,
  "y": 260,
  "width": 260,
  "height": 28,
  "variant": "primary",
  "min_value": 0,
  "max_value": 100,
  "value": 68,
  "fill_color": "#0F6A80",
  "text_visible": true,
  "orientation": "horizontal",
  "border_radius": 6
}
```
**`bar`** (`Bar`):
```json
{
  "type": "bar",
  "name": "bar_tank_level",
  "x": 860,
  "y": 140,
  "width": 80,
  "height": 180,
  "min_value": 0,
  "max_value": 100,
  "value": 55,
  "tag_id": -1
}
```

## 5. 原生模板高级控件（共 44 类：31 安全 / 13 上下文依赖高危）

所有原生模板控件同样采用顶层 `type`, `x`, `y`, `width`, `height`, `name`, `tag_id`, `extra`, `events`。
修改 `extra` 属性前**必须先调 `itp_widget_schema(kind="<type>")`** 获取精确 Qt 属性名与枚举值。

### 5.1 已实测单实例安全（31 类，可直接使用）

| `type` | 底层 Qt 类 | 默认尺寸 |
| :--- | :--- | :---: |
| `alarm_bar` | `AlarmBar` | 100×40 |
| `alarm_view` | `AlarmView` | 360×200 |
| `bar_code` | `BarCode` | 100×40 |
| `bezier` | `Bezier` | 100×40 |
| `c_watch_pin` | `CWatchPin` | 200×200 |
| `canvas` | `CanvasItem` | 100×100 |
| `dyn_curve` | `DynCurve` | 100×100 |
| `flow_block` | `FlowBlock` | 100×40 |
| `gauge` | `Gauge` | 150×150 |
| `gif_display` | `GifDisplayItem` | 100×100 |
| `graphic_io_field` | `GraphicIOField` | 100×100 |
| `graphic_switch` | `GraphicSwitch` | 80×151 |
| `graphics_view` | `GraphicsView` | 100×100 |
| `ino_meter` | `InoMeter` | 300×300 |
| `knob` | `Knob` | 150×150 |
| `led_light` | `LedLightItem` | 150×150 |
| `meter` | `Meter` | 200×120 |
| `pie_chart` | `PieChart` | 200×120 |
| `polygon` | `PolygonItem` | 100×40 |
| `polyline` | `PolylineItem` | 100×40 |
| `qr_code` | `QRCodeItem` | 100×100 |
| `report_view` | `ReportView` | 400×200 |
| `round_progress_bar` | `RoundProgressBarItem` | 200×200 |
| `simple_graphics_view` | `SimpleGraphicsView` | 100×100 |
| `slider` | `Slider` | 100×200 |
| `symbolic_io_field` | `SymbolicIOField` | 196×36 |
| `table` | `Table` | 100×100 |
| `text_switch` | `TextSwitch` | 100×40 |
| `timer` | `TimerItem` | 100×40 |
| `trend_view` | `TrendView` | 395×200 |
| `xy_curve` | `XYCurve` | 400×200 |

### 5.2 上下文依赖崩溃高危控件（13 类，默认禁止生成）

> 以下控件在缺少对应工程上下文（报警查询、配方库、画中画、WiFi 配置等）时会导致 ITP 崩溃，`itp_hmiproj_rebuild` 默认拦截：

| `type` | 底层 Qt 类 |
| :--- | :--- |
| `alarm_query_view` | `AlarmQueryView` |
| `array_table_view` | `ArrayTableView` |
| `data_view` | `DataView` |
| `database_view` | `DataBaseView` |
| `embed_screen_view` | `EmbedScreenView` |
| `file_browser_view` | `FileBrowserView` |
| `group_data_view` | `GroupDataView` |
| `io_monitor_view` | `IoMonitorView` |
| `operation_record_view` | `OperationRecordView` |
| `recipe_view` | `RecipeView` |
| `set_iot_wifi_ip` | `SetIotWiFiIp` |
| `tag_monitor_view` | `TagMonitorView` |
| `user_view` | `UserView` |

## 6. 交互、导航与 30 类语义事件动作

- **按钮快捷导航字段**（推荐优先使用，无需手写 `events`）：`navigate_to: "<screen_key>"`、`navigate_back: true`、`open_popup: "<popup_key>"`、`close_popup: "self"`、`close_all_popups: true`。
- **事件表结构**：`events: [{"trigger": "press", "actions": [{"type": "<action_type>", "params": {...}}]}]`。
- **已验证 30 类语义动作 `type`**：`activate_screen_by_number`, `alarm_view_acknowledge_alarm`, `alarm_view_show_operator_notes`, `decrease_value`, `delete_data_record`, `get_data_record_from_plc`, `get_data_record_name`, `get_data_record_tags_from_plc`, `get_password`, `get_user_name`, `increase_value`, `invert_bit`, `invert_bit_in_tag`, `load_data_record`, `log_tag_group`, `logoff`, `logon`, `open_control_panel`, `publish_tag`, `random`, `reset_bit`, `run_script`, `save_data_record`, `set_bit`, `set_bit_in_tag`, `set_data_record_tags_to_plc`, `set_data_record_to_plc`, `set_language`, `set_recipe_tags`, `set_value`。

## 7. `itp_hmiproj_configure` 6 大工程子系统 JSON 样例

调用 `itp_hmiproj_configure(project_path, action="write", out_path, ...)` 一次原子配置脚本、调度、历史、趋势、配方与 MQTT：
```json
{
  "scripts": [
    {
      "name": "calc_speed",
      "body": "var s = SmartTags(\"LineSpeed\");\nif (s > 100) { SmartTags(\"OverSpeed\") = 1; }",
      "comment": "线速度监控脚本"
    }
  ],
  "schedulers": [
    {
      "name": "Sched_1s",
      "event": "1s",
      "actions": [
        {
          "type": "run_script",
          "script": "calc_speed"
        }
      ]
    }
  ],
  "data_logs": [
    {
      "name": "Log_Process",
      "records": 50000,
      "path": "SDCard",
      "logging_method": "circular",
      "tags": [
        {
          "name": "LineSpeed",
          "cycle": "1s",
          "mode": "cyclic"
        }
      ]
    }
  ],
  "alarm_logs": [
    {
      "name": "Log_Alarm",
      "records": 20000,
      "path": "SDCard",
      "alarm_classes": [
        "Errors",
        "Warnings"
      ]
    }
  ],
  "trends": [
    {
      "name": "SpeedCurve",
      "screen": "Main",
      "control": "TrendView_1",
      "tag": "LineSpeed",
      "trend_type": "data_log",
      "data_log": "Log_Process",
      "color": "#3B82F6"
    }
  ],
  "recipes": [
    {
      "name": "Recipe_Slitter",
      "elements": [
        {
          "name": "TargetSpeed",
          "tag": "LineSpeed"
        },
        {
          "name": "TensionSet",
          "tag": "TensionPV"
        }
      ],
      "records": [
        {
          "name": "标准膜",
          "values": {
            "TargetSpeed": "120",
            "TensionSet": "45"
          }
        }
      ]
    }
  ],
  "mqtt": {
    "broker": {
      "host": "192.168.1.50",
      "port": 1883,
      "client_id": "hmi_line1",
      "username": "hmi",
      "password": "secret"
    },
    "publishes": [
      {
        "name": "Pub_Speed",
        "topic": "factory/line1/speed",
        "qos": 1,
        "entries": [
          {
            "key": "speed",
            "tag": "LineSpeed"
          }
        ]
      }
    ],
    "subscribes": [
      {
        "name": "Sub_Cmd",
        "topic": "factory/line1/cmd",
        "qos": 1,
        "entries": [
          {
            "key": "start",
            "tag": "StartCmd"
          }
        ]
      }
    ]
  }
}
```

## 8. `itp_import_point_table` 点表批量导入

- 支持 `CSV` / `TSV` / `JSON` 文件路径或原文，自动识别中英文列名（`变量名`/`name`、`连接`/`connection`、`驱动`/`driver`、`数据类型`/`data_type`、`地址`/`address`、`角色`/`role`=`command|setpoint|feedback`、`画面`/`screen`、`控件`/`control`）。
- `mode="parse"` 输出校验规范后的 `connections`/`tags`/`bindings`；`mode="merge_spec"` 直接合入 `ProjectSpec` 并做全量校验；`mode="apply_hmiproj"` 无损写入加密 `.hmiproj` 副本。
