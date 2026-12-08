# ITP Qt QSS 与原生样式实战速查表

汇川 InoTouchPad (`V1R7C03SPC2`, Qt 4.8.6) 同时使用 **Qt QSS (`styleSheet`)** 与 **原生控件属性** 控制外观，以下均为实机验证结论：

## 1. 实机验证过的控件渲染规则
| 控件类型 | 推荐外观实现方式 | 实测结论 |
| :--- | :--- | :--- |
| `card` / `rect` (`RectItem`) | 原生属性 `backgroundColor` + `foregroundColor` + `penWidth` + `penStyle` + `drawShape=1`（圆角矩形） | **最稳妥**：纯色底、边框、圆角、虚线（`border_style`）原生支持 |
| `ellipse` (`EllipseItem`) | 原生属性 `backgroundColor` + `foregroundColor` + `penWidth` + `penStyle` + `fillStyle` | **100% 实测完美渲染**（纯色、透明环、虚线、`border_width=0` 无描边、小圆点；`extra.startangle`/`spanangle` 单位为 1/16 度） |
| `line` (`Line`) | 原生属性 `line` + `foregroundColor` + `penWidth` + `penStyle`（可选 `extra.lineEndStyle=1` 箭头） | **100% 实测完美渲染**（任意方向、线宽、`border_style` 虚/点/点划线） |
| `text` (`TextField`) | 字体/颜色走 `styleSheet`；纯色底（如徽章/顶栏）必须叠加原生 `fillStyle=1` + `backgroundColor`；带圆角（`border_radius > 0`）或带边框（`border_width > 0`）时由编译器自动降级为 `RectItem` + 透明无边框 `TextField` | `TextField` 默认 `fillStyle=0` 透明，且原生不支持圆角与边框 |
| `button` (`Button`) | `QPushButton, QWidget { color; background-color; border; border-radius; font-size; font-weight; }` | **100% 实测完美渲染** |
| `number_field` / `string_field` | `QSSLineEdit { color; background-color; border; border-radius; font-size; }` | **100% 实测完美渲染** |
| `datetime` (`DateTimeField`) | `QSSLineEdit { color; background-color; border; border-radius; }` + `font` / `i18nFonts` | **100% 实测完美渲染**；支持 `show_date`/`show_time`/`show_weekday`/`date_format`/`time_format`（仅显示日期或仅时间）及可选 `padding_*` 方案 1 降级 |
| `progress_bar` (`ProgressBarItem`) | `QProgressBar { color; background-color; border; border-radius; text-align; }` + `QProgressBar::chunk { background-color; border-radius; }` + `font` / `i18nFonts` | **100% 实测完美渲染**；支持 `fill_color`/`value`/`min_value`/`max_value`/`text_visible`/`orientation`/`inverted`/`format`/`show_decimal` |

## 2. 安全可用的 QSS 属性
- `color: #16232E;`
- `background-color: #FFFFFF;` 或线性渐变 `qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #0078D4, stop:1 #005A9E);`
- `border: 1px solid #CFE0EC;`
- `border-radius: 6px;`
- `font-size: 16px;`、`font-weight: bold;`

## 3. 避免使用的属性
- `display: flex` / `display: grid`（Qt QSS 无效）
- `box-shadow`（Qt QSS 无效，请用 `RectItem` 卡片边框 + 浅灰背景差营造层次）
- `gap` / `calc()`（请直接在 DSL 中给出精确 `x, y, width, height`）

## 4. 左右内边距与圆角/边框文本实现规范（方案 1 自动降级）
- `text`（`TextField`）、`number_field`（`NumberIOField`）、`string_field`（`StringIOField`）与 `datetime`（`DateTimeField`）在 ITP 画布中内置约 **4px** 的水平文字边距，QSS `padding` 对文本绘制位置无效；此外 `TextField` 原生不支持圆角与边框。
- **有内边距要求时**（或 `text` 带 `border_radius > 0` / `border_width > 0` 时）：在 DSL 中设置 `padding_x` / `padding_left` / `padding_right`（或圆角/边框属性），编译器会自动将其降级为「底层圆角/描边 `RectItem`（`<name>_Frame`）+ 内缩透明无边框控件（按 `pad - 4px` 内缩，无内边距要求时不内缩）」，实现精确像素级内边距与圆角/描边外观。
- **无内边距要求且无边框圆角时**（例如居中对齐、默认贴边或纯色直角背景 `text`）：不传 `padding_*`（或为 `0`），保持编译为单个原生控件，不额外拆分。
