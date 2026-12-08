"""Zero-dependency Win32 non-activating dark frosted-glass HUD for itpeasy Desktop Bridge."""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Sequence
import ctypes
from ctypes import wintypes
from dataclasses import asdict, dataclass
import json
import math
import os
from pathlib import Path
import struct
import sys
import threading
import time
from typing import Any

WIDGET_TYPE_LABELS_ZH: dict[str, str] = {
    "card": "卡片",
    "text": "文本",
    "rect": "矩形",
    "ellipse": "椭圆",
    "line": "线条",
    "button": "按钮",
    "bit_button": "位按钮",
    "word_button": "字按钮",
    "number_field": "数值框",
    "string_field": "文本框",
    "bit_indicator": "位指示灯",
    "word_indicator": "字指示灯",
    "datetime": "时间显示",
    "progress_bar": "进度条",
    "bar": "棒图",
    "gauge": "仪表盘",
    "meter": "仪表",
    "ino_meter": "表盘",
    "knob": "旋钮",
    "slider": "滑块",
    "led_light": "LED指示灯",
    "trend_view": "趋势图",
    "xy_curve": "XY曲线",
    "dyn_curve": "动态曲线",
    "pie_chart": "饼图",
    "table": "表格",
    "qr_code": "二维码",
    "bar_code": "条形码",
    "timer": "定时器",
    "text_switch": "文字开关",
    "graphic_switch": "图形开关",
    "symbolic_io_field": "下拉框",
    "graphic_io_field": "图形框",
    "alarm_view": "报警视图",
    "alarm_bar": "报警条",
    "recipe_view": "配方视图",
    "data_view": "数据视图",
}


def widget_type_label_zh(wtype: str) -> str:
    """Return a concise Chinese display name for a DSL widget type."""
    key = (wtype or "").strip().lower()
    return WIDGET_TYPE_LABELS_ZH.get(key, wtype or "控件")


def summarize_widgets_zh(widgets: Sequence[Any], *, max_groups: int = 4) -> str:
    """Summarize widget counts by Chinese type label in first-seen order."""
    if not widgets:
        return "0 个控件"
    counts: OrderedDict[str, int] = OrderedDict()
    for w in widgets:
        wtype = getattr(w, "type", None)
        if wtype is None and isinstance(w, dict):
            wtype = w.get("type", "")
        label = widget_type_label_zh(str(wtype or ""))
        counts[label] = counts.get(label, 0) + 1
    items = list(counts.items())
    parts = [f"{lbl}×{cnt}" for lbl, cnt in items[:max_groups]]
    text = "、".join(parts)
    if len(items) > max_groups:
        text += " 等"
    return text


def format_widget_step_zh(widget: Any, index: int, total: int) -> str:
    """Format a live step message such as `正在粘贴 [3/23] 按钮「一键启动」`."""
    wtype = getattr(widget, "type", None)
    wtext = getattr(widget, "text", None)
    wname = getattr(widget, "name", None)
    if isinstance(widget, dict):
        wtype = widget.get("type", "")
        wtext = widget.get("text")
        wname = widget.get("name")
    label = widget_type_label_zh(str(wtype or ""))
    title = (str(wtext).strip() if wtext is not None else "") or (
        str(wname).strip() if wname is not None else ""
    )
    if len(title) > 14:
        title = title[:13] + "…"
    suffix = f"「{title}」" if title else ""
    return f"正在粘贴 [{index}/{total}] {label}{suffix}"


@dataclass(slots=True)
class HudRecord:
    time_str: str
    status: str
    summary: str


@dataclass(slots=True)
class HudState:
    status: str = "idle"  # idle | working | success | warning | error
    headline: str = "就绪 · 等待画屏指令"
    detail: str = ""
    progress: float = 0.0
    updated_at: str = ""
    project_name: str = ""
    paste_count: int = 0
    widget_total: int = 0
    undo_count: int = 0


# ---------------------------------------------------------------------------
# Theme and persisted appearance settings
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HudTheme:
    """One selectable HUD colour theme."""

    key: str
    label: str
    bg_top: tuple[int, int, int]
    bg_bottom: tuple[int, int, int]
    accent: tuple[int, int, int]
    accent2: tuple[int, int, int]
    success: tuple[int, int, int]
    warning: tuple[int, int, int]
    danger: tuple[int, int, int]
    text: tuple[int, int, int]
    muted: tuple[int, int, int]
    faint: tuple[int, int, int]
    acrylic_tint: int  # AABBGGRR colour passed to SetWindowCompositionAttribute


THEMES: dict[str, HudTheme] = {
    "navy": HudTheme(
        key="navy",
        label="海军蓝",
        bg_top=(10, 17, 32),
        bg_bottom=(13, 27, 48),
        accent=(56, 189, 248),
        accent2=(34, 211, 238),
        success=(52, 211, 153),
        warning=(251, 191, 36),
        danger=(248, 113, 113),
        text=(244, 248, 255),
        muted=(155, 172, 195),
        faint=(108, 127, 152),
        acrylic_tint=0xB422120B,
    ),
    "graphite": HudTheme(
        key="graphite",
        label="石墨黑",
        bg_top=(17, 19, 25),
        bg_bottom=(22, 25, 34),
        accent=(129, 140, 248),
        accent2=(165, 180, 252),
        success=(74, 222, 128),
        warning=(251, 191, 36),
        danger=(251, 113, 133),
        text=(245, 245, 247),
        muted=(161, 161, 178),
        faint=(113, 113, 122),
        acrylic_tint=0xB4181616,
    ),
    "teal": HudTheme(
        key="teal",
        label="青绿",
        bg_top=(7, 24, 26),
        bg_bottom=(9, 32, 32),
        accent=(45, 212, 191),
        accent2=(245, 158, 11),
        success=(52, 211, 153),
        warning=(251, 191, 36),
        danger=(251, 113, 133),
        text=(240, 253, 250),
        muted=(159, 184, 181),
        faint=(109, 136, 133),
        acrylic_tint=0xB41A180B,
    ),
}

STATUS_LABELS_ZH: dict[str, str] = {
    "idle": "就绪",
    "working": "执行中",
    "success": "完成",
    "warning": "降级",
    "error": "异常",
}


@dataclass(slots=True)
class HudSettings:
    """User-selectable HUD appearance, persisted next to the user profile."""

    theme: str = "navy"
    density: str = "dashboard"  # dashboard | compact
    glass: bool = True


def default_hud_settings_path() -> Path:
    """Return the per-user HUD settings file path."""
    base = os.environ.get("APPDATA")
    if base:
        return Path(base) / "itpeasy" / "hud_settings.json"
    return Path.home() / ".itpeasy" / "hud_settings.json"


def load_hud_settings(path: Path | None = None) -> HudSettings:
    """Load HUD appearance settings, falling back to defaults on any problem."""
    target = Path(path) if path is not None else default_hud_settings_path()
    try:
        raw = target.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError, TypeError):
        return HudSettings()
    if not isinstance(data, dict):
        return HudSettings()

    theme = data.get("theme", "navy")
    if not isinstance(theme, str) or theme not in THEMES:
        theme = "navy"

    density = data.get("density", "dashboard")
    if density not in ("dashboard", "compact"):
        density = "dashboard"

    glass = data.get("glass", True)
    if isinstance(glass, str):
        glass = glass.strip().lower() not in ("off", "false", "0", "no")
    else:
        glass = bool(glass)

    return HudSettings(theme=theme, density=density, glass=glass)


def save_hud_settings(settings: HudSettings, path: Path | None = None) -> None:
    """Persist HUD appearance settings atomically; failures are intentionally ignored."""
    target = Path(path) if path is not None else default_hud_settings_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(asdict(settings), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(target)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Small pure helpers (unit-testable without a Win32 window)
# ---------------------------------------------------------------------------


def _rgb(r: int, g: int, b: int) -> int:
    return (int(r) & 0xFF) | ((int(g) & 0xFF) << 8) | ((int(b) & 0xFF) << 16)


def _status_color(theme: HudTheme, status: str) -> tuple[int, int, int]:
    """Return the accent colour for a HUD state."""
    if status in ("idle", "working"):
        return theme.accent
    if status == "success":
        return theme.success
    if status == "warning":
        return theme.warning
    if status == "error":
        return theme.danger
    return theme.muted


def _lerp_int(a: int, b: int, t: float) -> int:
    return int(round(a + (b - a) * t))


def _lerp_rgb(
    a: tuple[int, int, int],
    b: tuple[int, int, int],
    t: float,
) -> tuple[int, int, int]:
    return (_lerp_int(a[0], b[0], t), _lerp_int(a[1], b[1], t), _lerp_int(a[2], b[2], t))


def _rounded_inset(row: int, height: int, radius: int) -> int:
    """Horizontal inset of a rounded-rect row (row 0 is the top edge)."""
    if height <= 0 or radius <= 0:
        return 0
    r = max(0, min(int(radius), int(height) // 2))
    if r <= 0 or row < 0 or row >= height:
        return 0
    if row < r:
        dy = r - (row + 0.5)
    elif row >= height - r:
        dy = (row + 0.5) - (height - r)
    else:
        return 0
    return int(round(r - math.sqrt(max(0.0, r * r - dy * dy))))


def _rect_contains(rect: tuple[int, int, int, int], x: int, y: int) -> bool:
    rx, ry, rw, rh = rect
    return rx <= x < rx + rw and ry <= y < ry + rh


def _settings_rects(width: int, height: int) -> dict[str, tuple[int, int, int, int]]:
    """Return the settings sheet hit/draw rectangles for a given HUD size."""
    w = max(320, int(width))
    h = max(200, int(height))
    panel_x = 10
    panel_y = 50
    panel_w = w - 20
    panel_h = max(120, h - 60)
    rects: dict[str, tuple[int, int, int, int]] = {
        "close": (w - 36, 10, 24, 24),
        "gear": (w - 64, 10, 24, 24),
        "panel": (panel_x, panel_y, panel_w, panel_h),
        "done": (panel_x + panel_w - 60, panel_y + 7, 48, 20),
    }

    btn_x = panel_x + 52
    btn_w = max(120, panel_w - 52 - 14)
    theme_w = max(60, (btn_w - 8) // 3)
    theme_y = panel_y + 34
    rects["theme:navy"] = (btn_x, theme_y, theme_w, 24)
    rects["theme:graphite"] = (btn_x + theme_w + 4, theme_y, theme_w, 24)
    rects["theme:teal"] = (btn_x + 2 * (theme_w + 4), theme_y, theme_w, 24)

    density_y = panel_y + 64
    half_w = max(60, (btn_w - 4) // 2)
    rects["density:dashboard"] = (btn_x, density_y, half_w, 24)
    rects["density:compact"] = (btn_x + half_w + 4, density_y, half_w, 24)

    glass_y = panel_y + 94
    rects["glass:on"] = (btn_x, glass_y, half_w, 24)
    rects["glass:off"] = (btn_x + half_w + 4, glass_y, half_w, 24)

    rects["reset"] = (panel_x + 14, panel_y + panel_h - 30, 70, 20)
    return rects


_SETTINGS_TARGETS: tuple[str, ...] = (
    "done",
    "reset",
    "theme:navy",
    "theme:graphite",
    "theme:teal",
    "density:dashboard",
    "density:compact",
    "glass:on",
    "glass:off",
)


def _hit_target(width: int, height: int, settings_open: bool, x: int, y: int) -> str:
    """Return the interactive target under a client-space point."""
    rects = _settings_rects(width, height)
    for key in ("close", "gear"):
        if _rect_contains(rects[key], x, y):
            return key
    if settings_open:
        for key in _SETTINGS_TARGETS:
            if _rect_contains(rects[key], x, y):
                return key
    return ""


# ---------------------------------------------------------------------------
# Win32 HUD
# ---------------------------------------------------------------------------


class BridgeHudWindow:
    """Always-on-top, non-activating dark frosted-glass Win32 HUD (top-right by default)."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 17890,
        mode_badge: str = "Bridge",
        width: int = 420,
        height: int = 288,
        anchor: str = "top_right",
        offset_x: int = 280,
        offset_y: int = 144,
        max_records: int = 30,
        settings_path: Path | str | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.mode_badge = mode_badge
        self.width = int(width)
        self.height = int(height)
        self.anchor = anchor
        self.offset_x = int(offset_x)
        self.offset_y = int(offset_y)
        self._settings_path = (
            Path(settings_path) if settings_path is not None else default_hud_settings_path()
        )
        self._settings = HudSettings()
        self._active_height = self.height
        self._lock = threading.Lock()
        self._state = HudState(
            status="idle",
            headline="就绪 · 等待画屏指令",
            detail=f"http://{host}:{port} · 右上角 × 可暂时隐藏",
            progress=0.0,
            updated_at=time.strftime("%H:%M:%S"),
        )
        self._records: deque[HudRecord] = deque(maxlen=max_records)
        self._hwnd: int = 0
        self._hidden: bool = False
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._wndproc_ref: Any = None
        self._class_name = f"ItpEasyBridgeHud_{id(self)}"
        self._settings_open = False
        self._hover_target = ""
        self._pressed_target = ""
        self._tracking_leave = False
        self._paint_acrylic = False
        self._acrylic_active = False
        self._theme_handle: Any = None
        self._layered = False
        self._dpi_scale = 1.0
        self._px_width = self.width
        self._px_height = self.height
        self._initial_pos = (0, 0)

    def list_records(self, limit: int = 10) -> list[dict[str, str]]:
        with self._lock:
            items = list(self._records)[: max(0, limit)]
        return [
            {"time": r.time_str, "status": r.status, "summary": r.summary}
            for r in items
        ]

    def update(
        self,
        *,
        status: str | None = None,
        headline: str | None = None,
        detail: str | None = None,
        progress: float | None = None,
        project_name: str | None = None,
        kind: str | None = None,
        widget_count: int | None = None,
        record: bool | None = None,
    ) -> None:
        with self._lock:
            now_str = time.strftime("%H:%M:%S")
            if status is not None:
                self._state.status = str(status)
            if headline is not None:
                self._state.headline = str(headline)
            if detail is not None:
                self._state.detail = str(detail)
            if progress is not None:
                self._state.progress = max(0.0, min(1.0, float(progress)))
            if project_name:
                self._state.project_name = str(project_name)
            self._state.updated_at = now_str

            st_now = self._state.status
            if st_now in ("success", "warning"):
                if kind == "paste":
                    self._state.paste_count += 1
                    self._state.widget_total += max(0, int(widget_count or 0))
                elif kind == "undo":
                    self._state.undo_count += 1

            should_record = record if record is not None else (st_now in ("success", "warning", "error"))
            if should_record and self._state.headline:
                summary = self._state.headline
                if self._state.detail and kind in ("paste", "screenshot"):
                    summary = f"{summary} ({self._state.detail})"
                self._records.appendleft(
                    HudRecord(time_str=now_str, status=st_now, summary=summary)
                )
            hwnd = self._hwnd
        if hwnd and sys.platform == "win32":
            try:
                user32 = ctypes.WinDLL("user32", use_last_error=False)
                user32.PostMessageW(wintypes.HWND(hwnd), 0x8001, 0, 0)  # WM_APP + 1
            except Exception:
                pass

    def update_from_event(self, event: dict[str, Any]) -> None:
        self.update(
            status=event.get("status"),
            headline=event.get("headline"),
            detail=event.get("detail"),
            progress=event.get("progress"),
            project_name=event.get("project_name"),
            kind=event.get("kind"),
            widget_count=event.get("widget_count"),
            record=event.get("record"),
        )

    def start(self, *, wait_timeout: float = 2.0) -> bool:
        if sys.platform != "win32":
            return False
        if self._thread is not None and self._thread.is_alive():
            return bool(self._hwnd)
        self._settings = load_hud_settings(self._settings_path)
        self._active_height = self._height_for_density(self._settings.density)
        self._dpi_scale = 1.0
        self._px_width = self.width
        self._px_height = self._active_height
        self._settings_open = False
        self._hover_target = ""
        self._pressed_target = ""
        self._tracking_leave = False
        self._paint_acrylic = False
        self._hidden = False
        self._acrylic_active = False
        self._theme_handle = None
        self._layered = False
        self._ready.clear()
        self._thread = threading.Thread(target=self._run_loop, name="itpeasy-hud", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=wait_timeout)
        return bool(self._hwnd)

    def stop(self) -> None:
        hwnd = self._hwnd
        if hwnd and sys.platform == "win32":
            try:
                user32 = ctypes.WinDLL("user32", use_last_error=False)
                user32.PostMessageW(wintypes.HWND(hwnd), 0x8002, 0, 0)  # WM_APP + 2
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def _height_for_density(self, density: str) -> int:
        if density == "compact":
            return max(200, self.height - 56)
        return self.height

    def _save_settings(self) -> None:
        save_hud_settings(self._settings, self._settings_path)

    def _compute_initial_origin(self, work: wintypes.RECT | None) -> tuple[int, int]:
        scale = self._dpi_scale
        width = self._px_width
        height = self._px_height
        off_x = max(0, int(round(self.offset_x * scale)))
        off_y = max(0, int(round(self.offset_y * scale)))
        margin = max(1, int(round(12 * scale)))
        if work is None:
            return off_x, off_y
        if self.anchor == "top_right":
            x = int(work.right) - width - off_x
            y = int(work.top) + off_y
        elif self.anchor == "bottom_right":
            x = int(work.right) - width - off_x
            y = int(work.bottom) - height - off_y
        else:
            x = int(work.left) + off_x
            y = int(work.top) + off_y
        min_x = int(work.left) + margin
        max_x = max(min_x, int(work.right) - width - margin)
        min_y = int(work.top) + margin
        max_y = max(min_y, int(work.bottom) - height - margin)
        return max(min_x, min(x, max_x)), max(min_y, min(y, max_y))

    def _run_loop(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        msimg32 = ctypes.WinDLL("msimg32", use_last_error=True)
        try:
            dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        except Exception:
            dwmapi = None
        try:
            uxtheme = ctypes.WinDLL("uxtheme", use_last_error=True)
        except Exception:
            uxtheme = None

        LRESULT = ctypes.c_ssize_t
        WPARAM = ctypes.c_size_t
        LPARAM = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        class PAINTSTRUCT(ctypes.Structure):
            _fields_ = [
                ("hdc", wintypes.HDC),
                ("fErase", wintypes.BOOL),
                ("rcPaint", wintypes.RECT),
                ("fRestore", wintypes.BOOL),
                ("fIncUpdate", wintypes.BOOL),
                ("rgbReserved", ctypes.c_byte * 32),
            ]

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        class BITMAPINFO(ctypes.Structure):
            _fields_ = [
                ("bmiHeader", BITMAPINFOHEADER),
                ("bmiColors", wintypes.DWORD * 3),
            ]

        class MARGINS(ctypes.Structure):
            _fields_ = [
                ("cxLeftWidth", ctypes.c_int),
                ("cxRightWidth", ctypes.c_int),
                ("cyTopHeight", ctypes.c_int),
                ("cyBottomHeight", ctypes.c_int),
            ]

        class ACCENT_POLICY(ctypes.Structure):
            _fields_ = [
                ("AccentState", ctypes.c_int),
                ("AccentFlags", ctypes.c_int),
                ("GradientColor", wintypes.DWORD),
                ("AnimationId", ctypes.c_int),
            ]

        class WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
            _fields_ = [
                ("Attrib", ctypes.c_int),
                ("pvData", ctypes.c_void_p),
                ("cbData", ctypes.c_size_t),
            ]

        class DTTOPTS(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("crText", wintypes.COLORREF),
                ("crBorder", wintypes.COLORREF),
                ("crShadow", wintypes.COLORREF),
                ("iTextShadowType", ctypes.c_int),
                ("ptShadowOffset", wintypes.POINT),
                ("iBorderSize", ctypes.c_int),
                ("iFontPropId", ctypes.c_int),
                ("iColorPropId", ctypes.c_int),
                ("iStateId", ctypes.c_int),
                ("fApplyOverlay", wintypes.BOOL),
                ("iGlowSize", ctypes.c_int),
                ("pfnDrawTextCallback", ctypes.c_void_p),
                ("lParam", ctypes.c_ssize_t),
            ]

        class TRACKMOUSEEVENT(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("hwndTrack", wintypes.HWND),
                ("dwHoverTime", wintypes.DWORD),
            ]

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        user32.UnregisterClassW.restype = wintypes.BOOL
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.InvalidateRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT), wintypes.BOOL]
        user32.InvalidateRect.restype = wintypes.BOOL
        user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
        user32.SystemParametersInfoW.restype = wintypes.BOOL
        user32.SetLayeredWindowAttributes.argtypes = [
            wintypes.HWND,
            wintypes.COLORREF,
            wintypes.BYTE,
            wintypes.DWORD,
        ]
        user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
        user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
        user32.BeginPaint.restype = wintypes.HDC
        user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
        user32.EndPaint.restype = wintypes.BOOL
        user32.DrawTextW.argtypes = [
            wintypes.HDC,
            wintypes.LPCWSTR,
            ctypes.c_int,
            ctypes.POINTER(wintypes.RECT),
            wintypes.UINT,
        ]
        user32.DrawTextW.restype = ctypes.c_int
        user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        user32.LoadCursorW.restype = wintypes.HANDLE
        user32.SetCursor.argtypes = [wintypes.HANDLE]
        user32.SetCursor.restype = wintypes.HANDLE
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL
        user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        user32.ScreenToClient.restype = wintypes.BOOL
        user32.TrackMouseEvent.argtypes = [ctypes.POINTER(TRACKMOUSEEVENT)]
        user32.TrackMouseEvent.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HANDLE, wintypes.BOOL]
        user32.SetWindowRgn.restype = ctypes.c_int
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = LRESULT
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.PostQuitMessage.restype = None
        user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t

        swca = getattr(user32, "SetWindowCompositionAttribute", None)
        if swca is not None:
            swca.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWCOMPOSITIONATTRIBDATA)]
            swca.restype = wintypes.BOOL

        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        gdi32.CreateDIBSection.argtypes = [
            wintypes.HDC,
            ctypes.c_void_p,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),
            wintypes.HANDLE,
            wintypes.DWORD,
        ]
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        gdi32.BitBlt.argtypes = [
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.DWORD,
        ]
        gdi32.BitBlt.restype = wintypes.BOOL
        gdi32.CreateRoundRectRgn.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        gdi32.CreateRoundRectRgn.restype = wintypes.HANDLE
        gdi32.CreateFontW.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPCWSTR,
        ]
        gdi32.CreateFontW.restype = wintypes.HFONT
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.DeleteDC.restype = wintypes.BOOL
        gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
        gdi32.SetBkMode.restype = ctypes.c_int
        gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
        gdi32.SetTextColor.restype = wintypes.COLORREF

        msimg32.AlphaBlend.argtypes = [
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.DWORD,
        ]
        msimg32.AlphaBlend.restype = wintypes.BOOL

        if dwmapi is not None:
            dwmapi.DwmSetWindowAttribute.argtypes = [
                wintypes.HWND,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
            dwmapi.DwmExtendFrameIntoClientArea.argtypes = [wintypes.HWND, ctypes.POINTER(MARGINS)]
            dwmapi.DwmExtendFrameIntoClientArea.restype = ctypes.c_long

        if uxtheme is not None:
            uxtheme.OpenThemeData.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
            uxtheme.OpenThemeData.restype = wintypes.HANDLE
            uxtheme.CloseThemeData.argtypes = [wintypes.HANDLE]
            uxtheme.CloseThemeData.restype = ctypes.c_long
            uxtheme.DrawThemeTextEx.argtypes = [
                wintypes.HANDLE,
                wintypes.HDC,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.LPCWSTR,
                ctypes.c_int,
                wintypes.DWORD,
                ctypes.POINTER(wintypes.RECT),
                ctypes.c_void_p,
            ]
            uxtheme.DrawThemeTextEx.restype = ctypes.c_long

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

        set_thread_ctx = getattr(user32, "SetThreadDpiAwarenessContext", None)
        if set_thread_ctx is not None:
            set_thread_ctx.argtypes = [wintypes.HANDLE]
            set_thread_ctx.restype = wintypes.HANDLE
        set_process_aware = getattr(user32, "SetProcessDPIAware", None)
        if set_process_aware is not None:
            set_process_aware.argtypes = []
            set_process_aware.restype = wintypes.BOOL
        get_dpi_system = getattr(user32, "GetDpiForSystem", None)
        if get_dpi_system is not None:
            get_dpi_system.argtypes = []
            get_dpi_system.restype = wintypes.UINT
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.ReleaseDC.restype = ctypes.c_int
        gdi32.GetDeviceCaps.argtypes = [wintypes.HDC, ctypes.c_int]
        gdi32.GetDeviceCaps.restype = ctypes.c_int

        # Switch this UI thread to per-monitor DPI awareness. Without this,
        # Windows bitmap-stretches the HUD on a 125/150/200% display and every
        # glyph and border becomes blurry.
        try:
            if set_thread_ctx is not None:
                pseudo = (
                    0xFFFFFFFFFFFFFFFC
                    if ctypes.sizeof(ctypes.c_void_p) == 8
                    else 0xFFFFFFFC
                )
                set_thread_ctx(ctypes.c_void_p(pseudo))
        except Exception:
            pass
        try:
            if set_process_aware is not None:
                set_process_aware()
        except Exception:
            pass

        dpi = 96
        try:
            if get_dpi_system is not None:
                dpi = int(get_dpi_system())
        except Exception:
            dpi = 96
        if dpi <= 96:
            try:
                hdc_screen = user32.GetDC(None)
                if hdc_screen:
                    dpi = int(gdi32.GetDeviceCaps(hdc_screen, 88))  # LOGPIXELSY
                    user32.ReleaseDC(None, hdc_screen)
            except Exception:
                dpi = 96
        self._dpi_scale = max(1.0, min(2.5, dpi / 96.0))
        self._px_width = max(1, int(round(self.width * self._dpi_scale)))
        self._px_height = max(1, int(round(self._active_height * self._dpi_scale)))

        def P(value: float) -> int:
            return int(round(value * self._dpi_scale))

        WM_DESTROY = 0x0002
        WM_PAINT = 0x000F
        WM_ERASEBKGND = 0x0014
        WM_SETCURSOR = 0x0020
        WM_MOUSEACTIVATE = 0x0021
        WM_NCHITTEST = 0x0084
        WM_MOUSEMOVE = 0x0200
        WM_LBUTTONDOWN = 0x0201
        WM_LBUTTONUP = 0x0202
        WM_MOUSELEAVE = 0x02A3
        WM_HUD_UPDATE = 0x8001
        WM_HUD_QUIT = 0x8002
        MA_NOACTIVATE = 3
        HTCLIENT = 1
        HTCAPTION = 2
        SW_HIDE = 0
        SW_SHOWNOACTIVATE = 4
        SRCCOPY = 0x00CC0020
        DT_LEFT = 0x0000
        DT_CENTER = 0x0001
        DT_RIGHT = 0x0002
        DT_VCENTER = 0x0004
        DT_SINGLELINE = 0x0020
        DT_NOPREFIX = 0x0800
        DT_END_ELLIPSIS = 0x8000
        DTT_TEXTCOLOR = 0x00000001
        DTT_COMPOSITED = 0x00002000
        TME_LEAVE = 0x00000002
        IDC_ARROW = 32512
        IDC_HAND = 32649
        WS_EX_TOPMOST = 0x00000008
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_LAYERED = 0x00080000
        WS_EX_NOACTIVATE = 0x08000000
        GWL_EXSTYLE = -20
        WS_POPUP = 0x80000000
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010
        LWA_ALPHA = 0x00000002
        DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        DWMWA_WINDOW_CORNER_PREFERENCE = 33
        DWMWA_BORDER_COLOR = 34
        DWMWCP_ROUND = 2
        DWMWA_COLOR_NONE = 0xFFFFFFFE
        OUTER_RADIUS = 8
        CARD_RADIUS = 14
        STAT_RADIUS = 11
        RECORD_RADIUS = 12
        BUTTON_RADIUS = 8

        font_family = "Microsoft YaHei UI"

        def _font(height: int, weight: int) -> Any:
            return gdi32.CreateFontW(
                -max(1, P(height)), 0, 0, 0, weight,
                0, 0, 0,
                1, 0, 0, 5, 0,
                font_family,
            )

        font_brand = _font(13, 700)
        font_head = _font(16, 700)
        font_sub = _font(11, 400)
        font_small = _font(10, 400)
        font_tiny = _font(9, 400)
        font_note = _font(8, 400)
        font_stat = _font(15, 700)
        font_pill = _font(10, 700)
        font_badge = _font(9, 400)
        font_icon = _font(16, 400)
        font_settings = _font(11, 700)

        font_handles = [
            font_brand,
            font_head,
            font_sub,
            font_small,
            font_tiny,
            font_note,
            font_stat,
            font_pill,
            font_badge,
            font_icon,
            font_settings,
        ]

        def _make_topdown_dib(hdc_ref: int, w: int, h: int) -> tuple[int, ctypes.c_void_p]:
            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = 0
            bits = ctypes.c_void_p()
            hbmp = gdi32.CreateDIBSection(hdc_ref, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
            return int(hbmp or 0), bits

        def _fill_rgba(
            hdc: int,
            px_dc: int,
            px_bits: ctypes.c_void_p,
            x: int,
            y: int,
            rw: int,
            rh: int,
            rgb: tuple[int, int, int],
            alpha: int,
        ) -> None:
            if rw <= 0 or rh <= 0 or not px_bits.value:
                return
            r, g, b = rgb
            a = max(0, min(255, int(alpha)))
            pr = (r * a + 127) // 255
            pg = (g * a + 127) // 255
            pb = (b * a + 127) // 255
            ctypes.memmove(px_bits, struct.pack("<BBBB", pb, pg, pr, a), 4)
            msimg32.AlphaBlend(hdc, int(x), int(y), int(rw), int(rh), px_dc, 0, 0, 1, 1, 0x01FF0000)

        def _fill_design_rect(
            hdc: int,
            px_dc: int,
            px_bits: ctypes.c_void_p,
            x: int,
            y: int,
            w: int,
            h: int,
            rgb: tuple[int, int, int],
            alpha: int,
        ) -> None:
            _fill_rgba(
                hdc, px_dc, px_bits,
                P(x), P(y), max(1, P(w)), max(1, P(h)),
                rgb, alpha,
            )

        def _fill_rounded_rect(
            hdc: int,
            px_dc: int,
            px_bits: ctypes.c_void_p,
            x: int,
            y: int,
            w: int,
            h: int,
            radius: int,
            top_rgb: tuple[int, int, int],
            top_alpha: int,
            bottom_rgb: tuple[int, int, int],
            bottom_alpha: int,
        ) -> None:
            x, y, w, h, radius = P(x), P(y), max(1, P(w)), max(1, P(h)), P(radius)
            if w <= 0 or h <= 0:
                return
            r = max(0, min(int(radius), w // 2, h // 2))
            den = max(1, h - 1)
            for row in range(h):
                t = row / den
                rgb = _lerp_rgb(top_rgb, bottom_rgb, t)
                alpha = _lerp_int(top_alpha, bottom_alpha, t)
                inset = _rounded_inset(row, h, r)
                _fill_rgba(hdc, px_dc, px_bits, x + inset, y + row, w - 2 * inset, 1, rgb, alpha)

        def _fill_vertical_gradient(
            hdc: int,
            px_dc: int,
            px_bits: ctypes.c_void_p,
            x: int,
            y: int,
            w: int,
            h: int,
            top_rgb: tuple[int, int, int],
            top_alpha: int,
            bottom_rgb: tuple[int, int, int],
            bottom_alpha: int,
        ) -> None:
            x, y, w, h = P(x), P(y), max(1, P(w)), max(1, P(h))
            if w <= 0 or h <= 0:
                return
            den = max(1, h - 1)
            for row in range(h):
                t = row / den
                rgb = _lerp_rgb(top_rgb, bottom_rgb, t)
                alpha = _lerp_int(top_alpha, bottom_alpha, t)
                _fill_rgba(hdc, px_dc, px_bits, x, y + row, w, 1, rgb, alpha)

        def _stroke_rounded_rect(
            hdc: int,
            px_dc: int,
            px_bits: ctypes.c_void_p,
            x: int,
            y: int,
            w: int,
            h: int,
            radius: int,
            rgb: tuple[int, int, int],
            alpha: int,
        ) -> None:
            x, y, w, h, radius = P(x), P(y), max(1, P(w)), max(1, P(h)), P(radius)
            if w <= 0 or h <= 0:
                return
            r = max(0, min(int(radius), w // 2, h // 2))
            if h == 1:
                _fill_rgba(hdc, px_dc, px_bits, x, y, w, 1, rgb, alpha)
                return
            top_inset = _rounded_inset(0, h, r)
            bottom_inset = _rounded_inset(h - 1, h, r)
            _fill_rgba(hdc, px_dc, px_bits, x + top_inset, y, w - 2 * top_inset, 1, rgb, alpha)
            _fill_rgba(hdc, px_dc, px_bits, x + bottom_inset, y + h - 1, w - 2 * bottom_inset, 1, rgb, alpha)
            for row in range(1, h - 1):
                inset = _rounded_inset(row, h, r)
                _fill_rgba(hdc, px_dc, px_bits, x + inset, y + row, 1, 1, rgb, alpha)
                _fill_rgba(hdc, px_dc, px_bits, x + w - 1 - inset, y + row, 1, 1, rgb, alpha)

        def _fill_circle(
            hdc: int,
            px_dc: int,
            px_bits: ctypes.c_void_p,
            cx: int,
            cy: int,
            radius: int,
            rgb: tuple[int, int, int],
            alpha: int,
        ) -> None:
            cx, cy, radius = P(cx), P(cy), max(1, P(radius))
            if radius <= 0:
                return
            for dy in range(-radius, radius + 1):
                half = int(round(math.sqrt(max(0.0, radius * radius - dy * dy))))
                _fill_rgba(hdc, px_dc, px_bits, cx - half, cy + dy, 2 * half + 1, 1, rgb, alpha)

        def _draw_card(
            hdc: int,
            px_dc: int,
            px_bits: ctypes.c_void_p,
            x: int,
            y: int,
            w: int,
            h: int,
            radius: int,
            top_rgb: tuple[int, int, int],
            top_alpha: int,
            bottom_rgb: tuple[int, int, int],
            bottom_alpha: int,
            border_rgb: tuple[int, int, int],
            border_alpha: int,
        ) -> None:
            if w <= 0 or h <= 0:
                return
            _fill_rounded_rect(
                hdc, px_dc, px_bits, x, y, w, h, radius,
                top_rgb, top_alpha, bottom_rgb, bottom_alpha,
            )
            _stroke_rounded_rect(hdc, px_dc, px_bits, x, y, w, h, radius, border_rgb, border_alpha)

        def _draw_text(
            hdc: int,
            text: str,
            rect: wintypes.RECT,
            rgb: tuple[int, int, int],
            flags: int,
        ) -> None:
            rect = wintypes.RECT(P(rect.left), P(rect.top), P(rect.right), P(rect.bottom))
            col = _rgb(*rgb)
            use_theme_text = bool(self._paint_acrylic and self._theme_handle)
            if use_theme_text and uxtheme is not None:
                opts = DTTOPTS()
                opts.dwSize = ctypes.sizeof(DTTOPTS)
                opts.dwFlags = DTT_TEXTCOLOR | DTT_COMPOSITED
                opts.crText = col
                rc_copy = wintypes.RECT(rect.left, rect.top, rect.right, rect.bottom)
                hr = uxtheme.DrawThemeTextEx(
                    self._theme_handle, hdc, 1, 1, text, -1, flags,
                    ctypes.byref(rc_copy), ctypes.byref(opts),
                )
                if hr == 0:
                    return
            gdi32.SetTextColor(hdc, col)
            user32.DrawTextW(hdc, text, -1, ctypes.byref(rect), flags)

        def _draw_setting_button(
            hdc: int,
            px_dc: int,
            px_bits: ctypes.c_void_p,
            rect: tuple[int, int, int, int],
            text: str,
            selected: bool,
            hovered: bool,
            pressed: bool,
            palette: HudTheme,
            font: Any,
            swatch_rgb: tuple[int, int, int] | None = None,
        ) -> None:
            x, y, w, h = rect
            border_rgb = palette.accent if selected else (255, 255, 255)
            border_alpha = 150 if selected else (40 if hovered or pressed else 26)
            fill_alpha = 26 if selected else (16 if hovered or pressed else 8)
            _draw_card(
                hdc, px_dc, px_bits, x, y, w, h, BUTTON_RADIUS,
                (255, 255, 255), fill_alpha,
                (255, 255, 255), fill_alpha,
                border_rgb, border_alpha,
            )
            if swatch_rgb is not None:
                sw = 8
                _fill_rounded_rect(
                    hdc, px_dc, px_bits,
                    x + 8, y + (h - sw) // 2, sw, sw, 2,
                    swatch_rgb, 235, swatch_rgb, 235,
                )
                text_rect = wintypes.RECT(x + 22, y, x + w - 6, y + h)
                text_flags = DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX | DT_END_ELLIPSIS
            else:
                text_rect = wintypes.RECT(x + 2, y, x + w - 2, y + h)
                text_flags = DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX | DT_END_ELLIPSIS
            text_color = palette.text if (selected or hovered or pressed) else palette.muted
            gdi32.SelectObject(hdc, font)
            _draw_text(hdc, text, text_rect, text_color, text_flags)

        def _draw_settings_panel(
            hdc: int,
            px_dc: int,
            px_bits: ctypes.c_void_p,
            palette: HudTheme,
            rects: dict[str, tuple[int, int, int, int]],
        ) -> None:
            panel = rects["panel"]
            panel_alpha = 255
            _draw_card(
                hdc, px_dc, px_bits,
                panel[0], panel[1], panel[2], panel[3], CARD_RADIUS,
                palette.bg_top, panel_alpha,
                palette.bg_bottom, panel_alpha,
                (255, 255, 255), 30,
            )

            panel_x, panel_y, panel_w, panel_h = panel
            gdi32.SelectObject(hdc, font_settings)
            _draw_text(
                hdc, "外观设置",
                wintypes.RECT(panel_x + 14, panel_y + 6, panel_x + 160, panel_y + 28),
                palette.text,
                DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX,
            )

            done = rects["done"]
            _draw_setting_button(
                hdc, px_dc, px_bits, done, "完成",
                False,
                self._hover_target == "done",
                self._pressed_target == "done",
                palette, font_tiny,
            )

            row_specs = (
                ("主题", ("theme:navy", "theme:graphite", "theme:teal")),
                ("密度", ("density:dashboard", "density:compact")),
                ("玻璃", ("glass:on", "glass:off")),
            )
            theme_labels = {key: theme.label for key, theme in THEMES.items()}
            for label, keys in row_specs:
                first = rects[keys[0]]
                gdi32.SelectObject(hdc, font_tiny)
                _draw_text(
                    hdc, label,
                    wintypes.RECT(panel_x + 14, first[1] + 5, panel_x + 48, first[1] + 19),
                    palette.muted,
                    DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX,
                )
                for key in keys:
                    rect = rects[key]
                    if key.startswith("theme:"):
                        theme_key = key.split(":", 1)[1]
                        text = theme_labels.get(theme_key, theme_key)
                        swatch = THEMES[theme_key].accent if theme_key in THEMES else palette.muted
                        selected = self._settings.theme == theme_key
                    elif key.startswith("density:"):
                        density_key = key.split(":", 1)[1]
                        text = "仪表盘" if density_key == "dashboard" else "紧凑"
                        swatch = None
                        selected = self._settings.density == density_key
                    else:
                        glass_key = key.split(":", 1)[1]
                        text = "Acrylic" if glass_key == "on" else "不透明降级"
                        swatch = None
                        selected = self._settings.glass == (glass_key == "on")
                    _draw_setting_button(
                        hdc, px_dc, px_bits, rect, text,
                        selected,
                        self._hover_target == key,
                        self._pressed_target == key,
                        palette, font_tiny, swatch,
                    )

            reset = rects["reset"]
            if panel_h >= 210:
                gdi32.SelectObject(hdc, font_tiny)
                _draw_text(
                    hdc, "提示：外观会立即生效；系统不支持 Acrylic 时自动降级。",
                    wintypes.RECT(
                        panel_x + 14, panel_y + 124,
                        panel_x + panel_w - 14, panel_y + 140,
                    ),
                    palette.faint,
                    DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX | DT_END_ELLIPSIS,
                )
            footer_line_y = reset[1] - 6
            _fill_design_rect(
                hdc, px_dc, px_bits,
                panel_x + 12, footer_line_y, panel_w - 24, 1,
                (255, 255, 255), 14,
            )
            _draw_setting_button(
                hdc, px_dc, px_bits, reset, "恢复默认",
                False,
                self._hover_target == "reset",
                self._pressed_target == "reset",
                palette, font_tiny,
            )
            note = "设置保存在本机"
            if not self._acrylic_active:
                note += " · 当前为降级玻璃"
            gdi32.SelectObject(hdc, font_note)
            _draw_text(
                hdc, note,
                wintypes.RECT(
                    reset[0] + reset[2] + 8,
                    reset[1] + 2,
                    panel_x + panel_w - 12,
                    reset[1] + 18,
                ),
                palette.faint,
                DT_RIGHT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX | DT_END_ELLIPSIS,
            )

        def _paint_hwnd(hwnd: int) -> None:
            ps = PAINTSTRUCT()
            hdc_real = user32.BeginPaint(hwnd, ctypes.byref(ps))
            if not hdc_real:
                return
            try:
                w, h = self.width, self._active_height
                pw, ph = self._px_width, self._px_height
                compact = self._settings.density == "compact"
                palette = THEMES.get(self._settings.theme, THEMES["navy"])
                use_acrylic = bool(self._acrylic_active and self._settings.glass)

                hdc = gdi32.CreateCompatibleDC(hdc_real)
                px_dc = gdi32.CreateCompatibleDC(hdc_real)
                if use_acrylic:
                    hbmp, bits = _make_topdown_dib(hdc_real, pw, ph)
                    if not hbmp or not bits.value:
                        use_acrylic = False
                        hbmp = gdi32.CreateCompatibleBitmap(hdc_real, pw, ph)
                        bits = ctypes.c_void_p()
                else:
                    hbmp = gdi32.CreateCompatibleBitmap(hdc_real, pw, ph)
                    bits = ctypes.c_void_p()

                px_bmp, px_bits = _make_topdown_dib(hdc_real, 1, 1)
                old_bmp = gdi32.SelectObject(hdc, hbmp)
                old_px = gdi32.SelectObject(px_dc, px_bmp)
                self._paint_acrylic = use_acrylic

                try:
                    if use_acrylic and bits.value:
                        ctypes.memset(bits, 0, pw * ph * 4)

                    with self._lock:
                        st = HudState(
                            status=self._state.status,
                            headline=self._state.headline,
                            detail=self._state.detail,
                            progress=self._state.progress,
                            updated_at=self._state.updated_at,
                            project_name=self._state.project_name,
                            paste_count=self._state.paste_count,
                            widget_total=self._state.widget_total,
                            undo_count=self._state.undo_count,
                        )
                        all_records = list(self._records)[:4]

                    status_rgb = _status_color(palette, st.status)
                    status_zh = STATUS_LABELS_ZH.get(st.status, st.status)

                    # Base glass. Acrylic path keeps the DIB transparent so DWM can
                    # blur the desktop; fallback paints an opaque vertical gradient.
                    if use_acrylic:
                        _fill_rounded_rect(
                            hdc, px_dc, px_bits, 0, 0, w, h, OUTER_RADIUS,
                            palette.bg_top, 82, palette.bg_bottom, 60,
                        )
                    else:
                        _fill_vertical_gradient(
                            hdc, px_dc, px_bits, 0, 0, w, h,
                            palette.bg_top, 255, palette.bg_bottom, 255,
                        )

                    # Top sheen and specular outer edge.
                    sheen_h = min(96, h)
                    _fill_vertical_gradient(
                        hdc, px_dc, px_bits, 0, 0, w, sheen_h,
                        (255, 255, 255), 18, (255, 255, 255), 0,
                    )
                    _stroke_rounded_rect(
                        hdc, px_dc, px_bits, 0, 0, w, h, OUTER_RADIUS,
                        (255, 255, 255), 34,
                    )
                    _fill_design_rect(
                        hdc, px_dc, px_bits,
                        OUTER_RADIUS, 1, w - 2 * OUTER_RADIUS, 1,
                        (255, 255, 255), 64,
                    )

                    # Status-coloured left edge accent, fading down.
                    accent_top = 18
                    accent_bottom = h - 18
                    accent_span = max(1, accent_bottom - accent_top)
                    _fill_vertical_gradient(
                        hdc, px_dc, px_bits, 1, accent_top, 2, accent_span,
                        status_rgb, 150, status_rgb, 0,
                    )

                    rects = _settings_rects(w, h)
                    pill_w, pill_h = 58, 22
                    pill_x = rects["gear"][0] - 8 - pill_w
                    pill_y = 11
                    badge_rect = (150, 13, 62, 18)
                    title_rect = (34, 10, 110, 34)

                    # Header divider.
                    _fill_design_rect(
                        hdc, px_dc, px_bits,
                        12, 43, w - 24, 1,
                        (255, 255, 255), 18,
                    )

                    # Status dot with a soft glow.
                    dot_cx, dot_cy = 20, 22
                    _fill_circle(hdc, px_dc, px_bits, dot_cx, dot_cy, 9, status_rgb, 18)
                    _fill_circle(hdc, px_dc, px_bits, dot_cx, dot_cy, 6, status_rgb, 46)
                    _fill_circle(hdc, px_dc, px_bits, dot_cx, dot_cy, 4, status_rgb, 255)

                    gdi32.SetBkMode(hdc, 1)
                    old_font = gdi32.SelectObject(hdc, font_brand)
                    _draw_text(
                        hdc, "itpeasy · Bridge",
                        wintypes.RECT(title_rect[0], title_rect[1], title_rect[0] + title_rect[2], title_rect[1] + title_rect[3]),
                        palette.text,
                        DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX | DT_END_ELLIPSIS,
                    )

                    permission_rgb = (
                        palette.success if self.mode_badge.lower() == "uiaccess"
                        else palette.warning if self.mode_badge.lower() == "admin"
                        else palette.muted
                    )
                    _draw_card(
                        hdc, px_dc, px_bits,
                        badge_rect[0], badge_rect[1], badge_rect[2], badge_rect[3], 9,
                        (255, 255, 255), 10, (255, 255, 255), 10,
                        (255, 255, 255), 20,
                    )
                    gdi32.SelectObject(hdc, font_badge)
                    _draw_text(
                        hdc, str(self.mode_badge).upper(),
                        wintypes.RECT(badge_rect[0] + 2, badge_rect[1], badge_rect[0] + badge_rect[2] - 2, badge_rect[1] + badge_rect[3]),
                        permission_rgb,
                        DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX | DT_END_ELLIPSIS,
                    )

                    _draw_card(
                        hdc, px_dc, px_bits,
                        pill_x, pill_y, pill_w, pill_h, 11,
                        status_rgb, 30, status_rgb, 30,
                        status_rgb, 92,
                    )
                    gdi32.SelectObject(hdc, font_pill)
                    _draw_text(
                        hdc, status_zh,
                        wintypes.RECT(pill_x, pill_y, pill_x + pill_w, pill_y + pill_h),
                        status_rgb,
                        DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX,
                    )

                    # Gear and close hover targets.
                    gear = rects["gear"]
                    close = rects["close"]
                    if self._hover_target == "gear" or self._pressed_target == "gear" or self._settings_open:
                        _fill_rounded_rect(
                            hdc, px_dc, px_bits, gear[0] + 1, gear[1] + 1, gear[2] - 2, gear[3] - 2, 7,
                            (255, 255, 255), 14, (255, 255, 255), 14,
                        )
                    if self._hover_target == "close" or self._pressed_target == "close":
                        _fill_rounded_rect(
                            hdc, px_dc, px_bits, close[0] + 1, close[1] + 1, close[2] - 2, close[3] - 2, 7,
                            (255, 255, 255), 14, (255, 255, 255), 14,
                        )

                    icon_active = self._settings_open or self._hover_target == "gear"
                    icon_rgb = palette.accent if self._settings_open else (palette.text if icon_active else palette.muted)
                    gx, gy = gear[0] + 5, gear[1] + 7
                    _fill_design_rect(hdc, px_dc, px_bits, gx, gy, 15, 1, icon_rgb, 150)
                    _fill_design_rect(hdc, px_dc, px_bits, gx, gy + 5, 15, 1, icon_rgb, 150)
                    _fill_design_rect(hdc, px_dc, px_bits, gx, gy + 10, 15, 1, icon_rgb, 150)
                    _fill_circle(hdc, px_dc, px_bits, gx + 4, gy, 2, icon_rgb, 255)
                    _fill_circle(hdc, px_dc, px_bits, gx + 9, gy + 5, 2, icon_rgb, 255)
                    _fill_circle(hdc, px_dc, px_bits, gx + 2, gy + 10, 2, icon_rgb, 255)

                    gdi32.SelectObject(hdc, font_icon)
                    close_color = palette.text if self._hover_target == "close" else palette.muted
                    _draw_text(
                        hdc, "×",
                        wintypes.RECT(close[0], close[1], close[0] + close[2], close[1] + close[3]),
                        close_color,
                        DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX,
                    )

                    # Hero status card.
                    hero_x, hero_y, hero_w = 12, 50, w - 24
                    hero_h = 82 if compact else 74
                    _draw_card(
                        hdc, px_dc, px_bits,
                        hero_x, hero_y, hero_w, hero_h, CARD_RADIUS,
                        (255, 255, 255), 18, (255, 255, 255), 9,
                        (255, 255, 255), 28,
                    )
                    gdi32.SelectObject(hdc, font_head)
                    _draw_text(
                        hdc, st.headline,
                        wintypes.RECT(hero_x + 12, hero_y + 7, hero_x + hero_w - 12, hero_y + 29),
                        palette.text,
                        DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX | DT_END_ELLIPSIS,
                    )
                    gdi32.SelectObject(hdc, font_sub)
                    detail_txt = st.detail or f"更新于 {st.updated_at}"
                    _draw_text(
                        hdc, detail_txt,
                        wintypes.RECT(hero_x + 12, hero_y + 28, hero_x + hero_w - 12, hero_y + 45),
                        palette.muted,
                        DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX | DT_END_ELLIPSIS,
                    )

                    progress_x = hero_x + 12
                    progress_w = hero_w - 24
                    progress_y = hero_y + hero_h - 18
                    progress_metric = (
                        f"{int(st.progress * 100)}%" if st.status == "working" or st.progress > 0
                        else st.updated_at
                    )
                    gdi32.SelectObject(hdc, font_small)
                    _draw_text(
                        hdc, progress_metric,
                        wintypes.RECT(progress_x + progress_w - 64, progress_y - 7, progress_x + progress_w, progress_y + 9),
                        palette.muted,
                        DT_RIGHT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX,
                    )
                    _fill_rounded_rect(
                        hdc, px_dc, px_bits,
                        progress_x, progress_y, progress_w - 74, 5, 2,
                        (255, 255, 255), 24, (255, 255, 255), 24,
                    )
                    if st.progress > 0:
                        fill_w = max(6, int((progress_w - 74) * st.progress))
                        if st.status in ("idle", "working"):
                            light = palette.accent2
                        else:
                            light = _lerp_rgb(status_rgb, (255, 255, 255), 0.34)
                        _fill_rounded_rect(
                            hdc, px_dc, px_bits,
                            progress_x, progress_y, fill_w, 5, 2,
                            status_rgb, 235, light, 235,
                        )

                    # Three stat tiles (dashboard density only).
                    if not compact:
                        stats_y = 132
                        stat_w = (w - 24 - 16) // 3
                        stat_values = (
                            ("粘贴", st.paste_count),
                            ("控件", st.widget_total),
                            ("撤销", st.undo_count),
                        )
                        for idx, (label, value) in enumerate(stat_values):
                            sx = 12 + idx * (stat_w + 8)
                            _draw_card(
                                hdc, px_dc, px_bits,
                                sx, stats_y, stat_w, 38, STAT_RADIUS,
                                (255, 255, 255), 14, (255, 255, 255), 8,
                                (255, 255, 255), 24,
                            )
                            gdi32.SelectObject(hdc, font_tiny)
                            _draw_text(
                                hdc, label,
                                wintypes.RECT(sx + 9, stats_y + 4, sx + stat_w - 9, stats_y + 15),
                                palette.faint,
                                DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX,
                            )
                            gdi32.SelectObject(hdc, font_stat)
                            _draw_text(
                                hdc, str(value),
                                wintypes.RECT(sx + 9, stats_y + 15, sx + stat_w - 9, stats_y + 34),
                                palette.text,
                                DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX,
                            )

                    # Project name + update time.
                    project_y = 140 if compact else 174
                    proj_label = st.project_name or f"{self.host}:{self.port}"
                    gdi32.SelectObject(hdc, font_tiny)
                    _draw_text(
                        hdc, f"工程 · {proj_label}",
                        wintypes.RECT(16, project_y, w - 140, project_y + 16),
                        palette.faint,
                        DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX | DT_END_ELLIPSIS,
                    )
                    _draw_text(
                        hdc, f"更新 {st.updated_at}",
                        wintypes.RECT(w - 134, project_y, w - 16, project_y + 16),
                        palette.faint,
                        DT_RIGHT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX,
                    )

                    # Recent activity records.
                    records_y = 162 if compact else 196
                    records_h = h - records_y - 12
                    visible_records = all_records[:2 if compact else 3]
                    _draw_card(
                        hdc, px_dc, px_bits,
                        12, records_y, w - 24, records_h, RECORD_RADIUS,
                        (255, 255, 255), 12, (255, 255, 255), 7,
                        (255, 255, 255), 22,
                    )
                    gdi32.SelectObject(hdc, font_small)
                    _draw_text(
                        hdc, "最近操作记录",
                        wintypes.RECT(21, records_y + 5, w - 100, records_y + 21),
                        palette.muted,
                        DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX,
                    )
                    gdi32.SelectObject(hdc, font_tiny)
                    _draw_text(
                        hdc, f"{len(visible_records)} 条",
                        wintypes.RECT(w - 96, records_y + 5, w - 21, records_y + 21),
                        palette.faint,
                        DT_RIGHT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX,
                    )
                    if not visible_records:
                        gdi32.SelectObject(hdc, font_small)
                        _draw_text(
                            hdc, "暂无操作记录 · 等待 AI 画屏指令",
                            wintypes.RECT(21, records_y + records_h // 2 - 8, w - 21, records_y + records_h // 2 + 8),
                            palette.faint,
                            DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX | DT_END_ELLIPSIS,
                        )
                    else:
                        row_y = records_y + (22 if compact else 24)
                        for idx, rec in enumerate(visible_records):
                            rec_rgb = _status_color(palette, rec.status)
                            _fill_circle(hdc, px_dc, px_bits, 24, row_y + 7, 2, rec_rgb, 235)
                            gdi32.SelectObject(hdc, font_tiny)
                            _draw_text(
                                hdc, rec.time_str,
                                wintypes.RECT(32, row_y, 82, row_y + 15),
                                palette.faint,
                                DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX,
                            )
                            gdi32.SelectObject(hdc, font_small)
                            _draw_text(
                                hdc, rec.summary,
                                wintypes.RECT(84, row_y, w - 21, row_y + 15),
                                palette.text if idx == 0 else palette.muted,
                                DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX | DT_END_ELLIPSIS,
                            )
                            row_y += 15

                    if self._settings_open:
                        _draw_settings_panel(hdc, px_dc, px_bits, palette, rects)

                    gdi32.SelectObject(hdc, old_font)
                    gdi32.BitBlt(hdc_real, 0, 0, pw, ph, hdc, 0, 0, SRCCOPY)
                finally:
                    gdi32.SelectObject(hdc, old_bmp)
                    gdi32.SelectObject(px_dc, old_px)
                    gdi32.DeleteObject(hbmp)
                    gdi32.DeleteObject(px_bmp)
                    gdi32.DeleteDC(hdc)
                    gdi32.DeleteDC(px_dc)
            finally:
                user32.EndPaint(hwnd, ctypes.byref(ps))

        def _apply_region(hwnd: int, height: int) -> None:
            width_px = self._px_width
            height_px = max(1, P(height))
            radius_px = max(1, P(OUTER_RADIUS))
            hrgn = gdi32.CreateRoundRectRgn(
                0, 0, width_px + 1, height_px + 1,
                2 * radius_px, 2 * radius_px,
            )
            if not hrgn:
                return
            if user32.SetWindowRgn(hwnd, hrgn, True):
                return  # the system owns the region after a successful call
            gdi32.DeleteObject(hrgn)

        def _apply_acrylic(hwnd: int, enabled: bool) -> bool:
            if not self._acrylic_active or swca is None:
                return False
            tint = THEMES.get(self._settings.theme, THEMES["navy"]).acrylic_tint
            try:
                accent = ACCENT_POLICY(4 if enabled else 0, 2 if enabled else 0, tint, 0)
                wcad = WINDOWCOMPOSITIONATTRIBDATA(
                    19,
                    ctypes.cast(ctypes.byref(accent), ctypes.c_void_p),
                    ctypes.sizeof(accent),
                )
                return bool(swca(hwnd, ctypes.byref(wcad)))
            except Exception:
                return False

        def _apply_settings_action(hwnd: int, target: str) -> None:
            changed = False
            if target == "close":
                self._settings_open = False
                self._hidden = True
                self._hover_target = ""
                self._pressed_target = ""
                user32.ShowWindow(hwnd, SW_HIDE)
                return
            if target == "gear":
                self._settings_open = not self._settings_open
                self._hover_target = "gear"
                changed = True
            elif target == "done":
                self._settings_open = False
                changed = True
            elif target.startswith("theme:"):
                theme_key = target.split(":", 1)[1]
                if theme_key in THEMES:
                    self._settings.theme = theme_key
                    self._save_settings()
                    _apply_acrylic(hwnd, self._settings.glass)
                    changed = True
            elif target.startswith("density:"):
                density = target.split(":", 1)[1]
                if density in ("dashboard", "compact"):
                    self._settings.density = density
                    self._active_height = self._height_for_density(density)
                    self._px_height = max(1, P(self._active_height))
                    self._save_settings()
                    user32.SetWindowPos(
                        hwnd, None, 0, 0, self._px_width, self._px_height,
                        SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE,
                    )
                    _apply_region(hwnd, self._active_height)
                    changed = True
            elif target.startswith("glass:"):
                enabled = target.split(":", 1)[1] == "on"
                self._settings.glass = enabled
                self._save_settings()
                _apply_acrylic(hwnd, enabled)
                if self._layered:
                    user32.SetLayeredWindowAttributes(
                        hwnd, 0, 255 if not enabled else 224, LWA_ALPHA,
                    )
                changed = True
            elif target == "reset":
                self._settings = HudSettings()
                self._active_height = self._height_for_density("dashboard")
                self._px_height = max(1, P(self._active_height))
                self._save_settings()
                _apply_acrylic(hwnd, True)
                if self._layered:
                    user32.SetLayeredWindowAttributes(hwnd, 0, 224, LWA_ALPHA)
                user32.SetWindowPos(
                    hwnd, None, self._initial_pos[0], self._initial_pos[1],
                    self._px_width, self._px_height,
                    SWP_NOZORDER | SWP_NOACTIVATE,
                )
                _apply_region(hwnd, self._active_height)
                changed = True
            if changed:
                user32.InvalidateRect(hwnd, None, False)

        def _client_xy(lparam: int) -> tuple[int, int]:
            return (
                ctypes.c_short(lparam & 0xFFFF).value,
                ctypes.c_short((lparam >> 16) & 0xFFFF).value,
            )

        def _client_from_screen(hwnd: int, sx: int, sy: int) -> tuple[int, int]:
            pt = wintypes.POINT()
            pt.x = int(sx)
            pt.y = int(sy)
            user32.ScreenToClient(hwnd, ctypes.byref(pt))
            return int(pt.x), int(pt.y)

        def _to_design(lx: int, ly: int) -> tuple[int, int]:
            scale = self._dpi_scale if self._dpi_scale > 0 else 1.0
            return int(round(lx / scale)), int(round(ly / scale))

        def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_ERASEBKGND:
                return 1
            if msg == WM_MOUSEACTIVATE:
                return MA_NOACTIVATE
            if msg == WM_SETCURSOR:
                hit_code = lparam & 0xFFFF
                if hit_code == HTCLIENT:
                    pt = wintypes.POINT()
                    if user32.GetCursorPos(ctypes.byref(pt)):
                        lx, ly = _to_design(*_client_from_screen(hwnd, pt.x, pt.y))
                        target = _hit_target(
                            self.width, self._active_height, self._settings_open, lx, ly,
                        )
                        user32.SetCursor(hcur_hand if target else hcur_arrow)
                        return 1
                return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))
            if msg == WM_NCHITTEST:
                sx, sy = _client_xy(lparam)
                lx, ly = _to_design(*_client_from_screen(hwnd, sx, sy))
                rects = _settings_rects(self.width, self._active_height)
                target = _hit_target(
                    self.width, self._active_height, self._settings_open, lx, ly,
                )
                if target:
                    return HTCLIENT
                if self._settings_open:
                    if _rect_contains(rects["panel"], lx, ly):
                        return HTCLIENT
                    if ly < 44:
                        return HTCAPTION
                    return HTCLIENT
                return HTCAPTION
            if msg == WM_MOUSEMOVE:
                lx, ly = _to_design(*_client_xy(lparam))
                target = _hit_target(
                    self.width, self._active_height, self._settings_open, lx, ly,
                )
                if target != self._hover_target:
                    self._hover_target = target
                    user32.InvalidateRect(hwnd, None, False)
                if not self._tracking_leave:
                    track = TRACKMOUSEEVENT()
                    track.cbSize = ctypes.sizeof(TRACKMOUSEEVENT)
                    track.dwFlags = TME_LEAVE
                    track.hwndTrack = hwnd
                    track.dwHoverTime = 0
                    if user32.TrackMouseEvent(ctypes.byref(track)):
                        self._tracking_leave = True
                return 0
            if msg == WM_MOUSELEAVE:
                self._tracking_leave = False
                self._hover_target = ""
                self._pressed_target = ""
                user32.InvalidateRect(hwnd, None, False)
                return 0
            if msg == WM_LBUTTONDOWN:
                lx, ly = _to_design(*_client_xy(lparam))
                target = _hit_target(
                    self.width, self._active_height, self._settings_open, lx, ly,
                )
                self._pressed_target = target
                if target:
                    self._hover_target = target
                user32.InvalidateRect(hwnd, None, False)
                return 0
            if msg == WM_LBUTTONUP:
                lx, ly = _to_design(*_client_xy(lparam))
                target = _hit_target(
                    self.width, self._active_height, self._settings_open, lx, ly,
                )
                pressed = self._pressed_target
                self._pressed_target = ""
                if pressed and target == pressed:
                    _apply_settings_action(hwnd, pressed)
                elif self._settings_open:
                    rects = _settings_rects(self.width, self._active_height)
                    if not _rect_contains(rects["panel"], lx, ly):
                        self._settings_open = False
                        user32.InvalidateRect(hwnd, None, False)
                return 0
            if msg == WM_HUD_UPDATE:
                if self._hidden:
                    with self._lock:
                        st_now = self._state.status
                    if st_now == "working":
                        self._hidden = False
                        self._settings_open = False
                        self._hover_target = ""
                        self._pressed_target = ""
                        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                user32.InvalidateRect(hwnd, None, False)
                return 0
            if msg == WM_HUD_QUIT:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_PAINT:
                _paint_hwnd(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        self._wndproc_ref = WNDPROC(_wndproc)
        hinst = kernel32.GetModuleHandleW(None)
        hcur_arrow = user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW))
        hcur_hand = user32.LoadCursorW(None, ctypes.c_void_p(IDC_HAND))
        self._tracking_leave = False

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.style = 0x0003  # CS_HREDRAW | CS_VREDRAW
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = hcur_arrow
        wc.lpszClassName = self._class_name

        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            self._ready.set()
            return

        work = wintypes.RECT()
        has_work = bool(user32.SystemParametersInfoW(48, 0, ctypes.byref(work), 0))
        pos_x, pos_y = self._compute_initial_origin(work if has_work else None)
        self._initial_pos = (pos_x, pos_y)

        hwnd = int(
            user32.CreateWindowExW(
                WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
                self._class_name,
                "itpeasy Bridge HUD",
                WS_POPUP,
                pos_x,
                pos_y,
                self._px_width,
                self._px_height,
                None,
                None,
                hinst,
                None,
            )
            or 0
        )
        self._hwnd = hwnd
        if hwnd:
            theme = None
            if uxtheme is not None:
                theme = uxtheme.OpenThemeData(hwnd, "CompositedWindow::Window") or uxtheme.OpenThemeData(hwnd, "Window")
            self._theme_handle = theme

            acrylic_ok = False
            if dwmapi is not None and swca is not None and theme:
                try:
                    dark_mode = ctypes.c_int(1)
                    dwmapi.DwmSetWindowAttribute(
                        hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE,
                        ctypes.byref(dark_mode), ctypes.sizeof(dark_mode),
                    )
                    round_pref = ctypes.c_int(DWMWCP_ROUND)
                    hr_round = dwmapi.DwmSetWindowAttribute(
                        hwnd, DWMWA_WINDOW_CORNER_PREFERENCE,
                        ctypes.byref(round_pref), ctypes.sizeof(round_pref),
                    )
                    no_border = wintypes.DWORD(DWMWA_COLOR_NONE)
                    dwmapi.DwmSetWindowAttribute(
                        hwnd, DWMWA_BORDER_COLOR,
                        ctypes.byref(no_border), ctypes.sizeof(no_border),
                    )
                    margins = MARGINS(-1, -1, -1, -1)
                    hr_ext = dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))
                    tint = THEMES.get(self._settings.theme, THEMES["navy"]).acrylic_tint
                    accent = ACCENT_POLICY(4, 2, tint, 0)
                    wcad = WINDOWCOMPOSITIONATTRIBDATA(
                        19,
                        ctypes.cast(ctypes.byref(accent), ctypes.c_void_p),
                        ctypes.sizeof(accent),
                    )
                    acrylic_ok = bool(
                        hr_round == 0 and hr_ext == 0 and swca(hwnd, ctypes.byref(wcad))
                    )
                except Exception:
                    acrylic_ok = False

            self._acrylic_active = acrylic_ok
            if not acrylic_ok:
                ex_style = int(user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE))
                user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex_style | WS_EX_LAYERED)
                user32.SetLayeredWindowAttributes(
                    hwnd, 0, 255 if not self._settings.glass else 224, LWA_ALPHA,
                )
                self._layered = True

            if not self._settings.glass:
                _apply_acrylic(hwnd, False)

            _apply_region(hwnd, self._active_height)
            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        self._ready.set()

        try:
            if not hwnd:
                return
            msg_st = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg_st), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg_st))
                user32.DispatchMessageW(ctypes.byref(msg_st))
        finally:
            if self._theme_handle and uxtheme is not None:
                try:
                    uxtheme.CloseThemeData(self._theme_handle)
                except Exception:
                    pass
            self._theme_handle = None
            self._hwnd = 0
            for font in font_handles:
                if font:
                    gdi32.DeleteObject(font)
            user32.UnregisterClassW(self._class_name, hinst)