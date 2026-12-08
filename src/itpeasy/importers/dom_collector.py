"""Zero-dependency Headless Chromium/Edge CDP DOM geometry & style collector (+ static HTML fallback)."""

from __future__ import annotations

import base64
from functools import partial
import hashlib
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
from typing import Any
from urllib import request as urlrequest
from urllib.parse import urlparse

from .ir import normalize_color_to_hex, parse_css_radius_px

DOM_EXTRACT_JS = r"""
(() => {
  const docEl = document.documentElement;
  const body = document.body || docEl;
  const rootStyle = body ? getComputedStyle(body) : null;
  const vw = window.innerWidth || docEl.clientWidth || 1024;
  const vh = window.innerHeight || docEl.clientHeight || 768;

  const parsePx = (v) => {
    const n = parseFloat(v);
    return Number.isFinite(n) ? n : 0;
  };

  const getDirectText = (el) => {
    let out = '';
    for (const child of el.childNodes) {
      if (child.nodeType === 3) {
        const t = child.nodeValue.replace(/\s+/g, ' ');
        out += t;
      }
    }
    return out.trim();
  };

  const computeEffectiveAlign = (cs) => {
    const ta = (cs.textAlign || '').toLowerCase();
    const disp = (cs.display || '').toLowerCase();
    if (disp.includes('flex') || disp.includes('grid')) {
      const dir = (cs.flexDirection || 'row').toLowerCase();
      const axis = dir.startsWith('column')
        ? (cs.alignItems || '').toLowerCase()
        : (cs.justifyContent || '').toLowerCase();
      if (axis === 'center') return 'center';
      if (axis === 'flex-end' || axis === 'end' || axis === 'right') return 'right';
      if (axis === 'flex-start' || axis === 'start' || axis === 'left') {
        if (ta === 'center' || ta === 'right' || ta === 'end') return ta;
        return 'left';
      }
    }
    return cs.textAlign;
  };

  const skipTags = new Set(['HTML', 'HEAD', 'SCRIPT', 'STYLE', 'META', 'LINK', 'TITLE', 'NOSCRIPT', 'BR']);
  const selfTextTags = new Set(['BUTTON', 'A', 'SELECT', 'OPTION', 'TEXTAREA', 'INPUT']);
  const results = [];
  let order = 0;

  const walk = (el, depth) => {
    if (!el || el.nodeType !== 1) return;
    const tag = el.tagName.toUpperCase();
    if (skipTags.has(tag)) return;

    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity || '1') <= 0) {
      return;
    }

    const r = el.getBoundingClientRect();
    const isLine = tag === 'HR' || (r.width >= 4 && r.height <= 4 && parsePx(cs.borderTopWidth) > 0);
    if (tag !== 'BODY' && (r.width <= 0.5 && !isLine) && (r.height <= 0.5 && !isLine)) {
      for (const ch of el.children) walk(ch, depth + 1);
      return;
    }

    const attrs = {};
    for (const attr of el.attributes) {
      if (
        attr.name.startsWith('data-') ||
        attr.name === 'role' ||
        attr.name === 'type' ||
        attr.name === 'href' ||
        attr.name === 'src' ||
        attr.name === 'placeholder' ||
        attr.name === 'value' ||
        attr.name === 'name' ||
        attr.name === 'min' ||
        attr.name === 'max'
      ) {
        attrs[attr.name] = attr.value;
      }
    }

    const bwTop = parsePx(cs.borderTopWidth);
    const bwLeft = parsePx(cs.borderLeftWidth);
    const bwRight = parsePx(cs.borderRightWidth);
    const bwBottom = parsePx(cs.borderBottomWidth);
    const borderW = Math.max(bwTop, bwLeft, bwRight, bwBottom);
    const borderCol = bwTop > 0 ? cs.borderTopColor : (bwRight > 0 ? cs.borderRightColor : (bwBottom > 0 ? cs.borderBottomColor : (bwLeft > 0 ? cs.borderLeftColor : cs.borderColor)));
    const borderStyle = bwTop > 0 ? cs.borderTopStyle : (bwRight > 0 ? cs.borderRightStyle : (bwBottom > 0 ? cs.borderBottomStyle : (bwLeft > 0 ? cs.borderLeftStyle : '')));

    const rawRadMax = Math.max(
      parsePx(cs.borderTopLeftRadius),
      parsePx(cs.borderTopRightRadius),
      parsePx(cs.borderBottomRightRadius),
      parsePx(cs.borderBottomLeftRadius)
    );
    const maxAllowedRad = (r.width > 0 && r.height > 0) ? Math.min(r.width, r.height) / 2 : rawRadMax;
    const clampedRad = Math.round(Math.min(rawRadMax, maxAllowedRad));

    if (tag !== 'BODY') {
      results.push({
        node_id: el.id || ('dom_' + order),
        tag: tag.toLowerCase(),
        role: el.getAttribute('role') || '',
        input_type: (tag === 'INPUT' ? (el.getAttribute('type') || 'text') : '').toLowerCase(),
        id_attr: el.id || '',
        class_name: typeof el.className === 'string' ? el.className : '',
        name: el.getAttribute('name') || el.getAttribute('aria-label') || '',
        attrs,
        depth,
        paint_order: order++,
        rect: {
          x: r.left,
          y: r.top,
          width: r.width,
          height: tag === 'HR' ? Math.max(r.height, borderW || 1) : r.height
        },
        style: {
          bg: cs.backgroundColor,
          bgImage: cs.backgroundImage || '',
          color: cs.color,
          borderColor: borderCol,
          borderWidth: Math.round(borderW),
          borderStyle: borderStyle,
          borderSides: [Math.round(bwTop), Math.round(bwRight), Math.round(bwBottom), Math.round(bwLeft)],
          borderRadius: clampedRad,
          paddingLeft: Math.round(parsePx(cs.paddingLeft)),
          paddingRight: Math.round(parsePx(cs.paddingRight)),
          accentColor: cs.accentColor || '',
          fontSize: Math.round(parsePx(cs.fontSize)),
          fontWeight: cs.fontWeight,
          textAlign: computeEffectiveAlign(cs),
          cursor: cs.cursor || '',
          opacity: parseFloat(cs.opacity || '1'),
          boxShadow: cs.boxShadow || '',
          hasShadow: Boolean(cs.boxShadow && cs.boxShadow !== 'none'),
          hasGradient: Boolean(cs.backgroundImage && cs.backgroundImage.includes('gradient'))
        },
        direct_text: getDirectText(el),
        full_text: (el.innerText || '').trim(),
        value: 'value' in el && el.value !== undefined ? String(el.value) : '',
        placeholder: el.getAttribute('placeholder') || '',
        href: el.getAttribute('href') || '',
        child_count: el.children.length
      });
    }

    // Inline SVG decorative vector: keep the SVG container box rather than internal path primitives
    if (tag === 'SVG') return;

    // For container elements that mix direct text nodes with child elements
    // (e.g. `<div class="pill"><span class="dot"></span>运行中</div>` or
    // `<div class="lab">基础张力<div class="unit">N/m</div></div>`), walk childNodes
    // in paint order and emit exact Range-measured synthetic text nodes so direct
    // text is never silently dropped when the parent maps to a `frame`/`card`.
    const emitMixedText = tag !== 'BODY' && el.children.length > 0 && !selfTextTags.has(tag);
    if (emitMixedText) {
      const parentAlign = computeEffectiveAlign(cs);
      for (const ch of el.childNodes) {
        if (ch.nodeType === 1) {
          walk(ch, depth + 1);
        } else if (ch.nodeType === 3) {
          const txt = (ch.nodeValue || '').replace(/\s+/g, ' ').trim();
          if (!txt) continue;
          const range = document.createRange();
          range.selectNodeContents(ch);
          const tr = range.getBoundingClientRect();
          if (tr.width <= 0.5 || tr.height <= 0.5) continue;
          results.push({
            node_id: 'dom_txt_' + order,
            tag: 'span',
            role: '',
            input_type: '',
            id_attr: '',
            class_name: '',
            name: '',
            attrs: {},
            depth: depth + 1,
            paint_order: order++,
            rect: { x: tr.left, y: tr.top, width: tr.width, height: tr.height },
            style: {
              bg: 'rgba(0, 0, 0, 0)',
              bgImage: '',
              color: cs.color,
              borderColor: '',
              borderWidth: 0,
              borderStyle: '',
              borderSides: [0, 0, 0, 0],
              borderRadius: 0,
              paddingLeft: 0,
              paddingRight: 0,
              accentColor: '',
              fontSize: Math.round(parsePx(cs.fontSize)),
              fontWeight: cs.fontWeight,
              textAlign: parentAlign,
              cursor: '',
              opacity: parseFloat(cs.opacity || '1'),
              boxShadow: '',
              hasShadow: false,
              hasGradient: false
            },
            direct_text: txt,
            full_text: txt,
            value: '',
            placeholder: '',
            href: '',
            child_count: 0
          });
        }
      }
      return;
    }

    for (const ch of el.children) {
      walk(ch, depth + 1);
    }
  };

  if (body) walk(body, 0);

  return {
    title: document.title || 'HTML Screen',
    width: vw,
    height: vh,
    bg_color: rootStyle ? rootStyle.backgroundColor : null,
    nodes: results
  };
})()
"""


def find_browser_executable(override: str | None = None) -> Path | None:
    """Locate Edge/Chrome executable for headless DOM layout extraction."""
    candidates: list[str] = []
    if override:
        candidates.append(override)
    env_path = os.environ.get("ITP_BROWSER_PATH")
    if env_path:
        candidates.append(env_path)
    for cmd in ("msedge", "msedge.exe", "chrome", "chrome.exe", "google-chrome", "chromium"):
        found = shutil.which(cmd)
        if found:
            candidates.append(found)
    candidates.extend(
        [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
    )
    for item in candidates:
        p = Path(item)
        if p.is_file():
            return p
    return None


def _pick_ephemeral_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _QuietStaticHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class _MinimalCDPWebSocket:
    """Zero-dependency RFC6455 client for local Chrome/Edge DevTools JSON-RPC."""

    def __init__(self, ws_url: str, *, timeout: float = 15.0) -> None:
        parsed = urlparse(ws_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(req.encode("ascii"))

        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise RuntimeError("WebSocket handshake closed unexpectedly.")
            buf.extend(chunk)
        header_end = buf.index(b"\r\n\r\n") + 4
        header_text = bytes(buf[:header_end]).decode("latin1")
        if "101" not in header_text.splitlines()[0]:
            raise RuntimeError(f"Unexpected WebSocket handshake status: {header_text.splitlines()[0]!r}")
        expected_accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if expected_accept not in header_text:
            raise RuntimeError("Invalid Sec-WebSocket-Accept header from DevTools.")
        self._rx_buf = bytearray(buf[header_end:])
        self._msg_id = 0

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass

    def _read_exact(self, n: int) -> bytes:
        while len(self._rx_buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._rx_buf)))
            if not chunk:
                raise EOFError("WebSocket connection closed while reading frame.")
            self._rx_buf.extend(chunk)
        out = bytes(self._rx_buf[:n])
        del self._rx_buf[:n]
        return out

    def _send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x81])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[idx % 4] for idx, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def _recv_message(self) -> dict[str, Any]:
        chunks = bytearray()
        opcode = 1
        while True:
            b1, b2 = self._read_exact(2)
            fin = (b1 & 0x80) != 0
            cur_op = b1 & 0x0F
            if cur_op != 0:
                opcode = cur_op
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask_key = self._read_exact(4) if masked else None
            data = self._read_exact(length)
            if mask_key is not None:
                data = bytes(b ^ mask_key[i % 4] for i, b in enumerate(data))

            if opcode == 0x8:  # close
                raise EOFError("DevTools WebSocket closed.")
            if opcode == 0x9:  # ping -> pong
                self._sock.sendall(b"\x8A\x00")
                continue
            if opcode == 0xA:  # pong
                continue
            chunks.extend(data)
            if fin:
                break
        return json.loads(chunks.decode("utf-8"))

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._msg_id += 1
        req_id = self._msg_id
        self._send_text(json.dumps({"id": req_id, "method": method, "params": params or {}}))
        while True:
            msg = self._recv_message()
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP error on {method}: {msg['error']}")
                return msg.get("result", {})


def collect_html_dom_via_browser(
    html_content: str | None = None,
    *,
    html_path: Path | None = None,
    base_dir: Path | None = None,
    viewport_width: int = 1024,
    viewport_height: int = 768,
    browser_path: str | None = None,
    timeout_seconds: float = 20.0,
    screenshot_path: Path | None = None,
) -> dict[str, Any]:
    """Render HTML inside headless Edge/Chrome and extract exact `getBoundingClientRect` + `getComputedStyle`."""
    exe = find_browser_executable(browser_path)
    if exe is None:
        raise FileNotFoundError("No Chromium/Edge executable found for headless DOM extraction.")

    temp_root = Path(tempfile.mkdtemp(prefix="itpeasy_dom_"))
    user_data_dir = temp_root / "profile"
    user_data_dir.mkdir(parents=True, exist_ok=True)
    proc: subprocess.Popen[bytes] | None = None
    httpd: ThreadingHTTPServer | None = None
    ws: _MinimalCDPWebSocket | None = None

    try:
        if html_path is not None:
            serve_dir = base_dir or html_path.parent
            target_rel = html_path.name
        else:
            serve_dir = temp_root / "site"
            serve_dir.mkdir(parents=True, exist_ok=True)
            (serve_dir / "index.html").write_text(html_content or "", encoding="utf-8")
            target_rel = "index.html"

        handler_cls = partial(_QuietStaticHandler, directory=str(serve_dir))
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        http_port = int(httpd.server_address[1])
        srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        srv_thread.start()

        cdp_port = _pick_ephemeral_port()
        cmd = [
            str(exe),
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            f"--remote-debugging-port={cdp_port}",
            f"--user-data-dir={user_data_dir}",
            f"--window-size={int(viewport_width)},{int(viewport_height)}",
            "about:blank",
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        opener = urlrequest.build_opener(urlrequest.ProxyHandler({}))
        deadline = time.monotonic() + timeout_seconds
        ws_url: str | None = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"Headless browser exited prematurely with code {proc.returncode}.")
            try:
                raw = opener.open(f"http://127.0.0.1:{cdp_port}/json/list", timeout=1.5).read()
                targets = json.loads(raw.decode("utf-8"))
                for tgt in targets:
                    if tgt.get("type") == "page" and tgt.get("webSocketDebuggerUrl"):
                        ws_url = str(tgt["webSocketDebuggerUrl"])
                        break
                if ws_url:
                    break
            except Exception:
                time.sleep(0.15)
        if not ws_url:
            raise TimeoutError(f"Timed out waiting for headless CDP target on port {cdp_port}.")

        ws = _MinimalCDPWebSocket(ws_url, timeout=timeout_seconds)
        ws.call("Page.enable")
        ws.call("Runtime.enable")
        ws.call(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": int(viewport_width),
                "height": int(viewport_height),
                "deviceScaleFactor": 1,
                "mobile": False,
            },
        )
        ws.call("Page.navigate", {"url": f"http://127.0.0.1:{http_port}/{target_rel}"})

        # Wait until load + font/tailwind layout stabilization
        while time.monotonic() < deadline:
            ready = ws.call(
                "Runtime.evaluate",
                {
                    "expression": (
                        "new Promise(r => {"
                        "  const fin = () => setTimeout(() => r(document.readyState), 120);"
                        "  if (document.readyState === 'complete') {"
                        "    (document.fonts && document.fonts.ready ? document.fonts.ready : Promise.resolve()).then(fin, fin);"
                        "  } else { r(document.readyState); }"
                        "})"
                    ),
                    "awaitPromise": True,
                    "returnByValue": True,
                },
            )
            val = ready.get("result", {}).get("value")
            if val == "complete":
                break
            time.sleep(0.1)

        eval_res = ws.call(
            "Runtime.evaluate",
            {"expression": DOM_EXTRACT_JS, "returnByValue": True},
        )
        exc_details = eval_res.get("exceptionDetails")
        if exc_details:
            raise RuntimeError(f"DOM extraction script error: {exc_details}")
        dom_data = eval_res.get("result", {}).get("value")
        if not isinstance(dom_data, dict):
            raise RuntimeError("DOM extraction returned unexpected empty payload.")
        dom_data["collector"] = "headless_browser"
        if screenshot_path is not None:
            shot = ws.call(
                "Page.captureScreenshot",
                {"format": "png", "fromSurface": True},
            )
            b64_data = shot.get("data")
            if isinstance(b64_data, str) and b64_data:
                out_shot = Path(screenshot_path)
                out_shot.parent.mkdir(parents=True, exist_ok=True)
                out_shot.write_bytes(base64.b64decode(b64_data))
                dom_data["screenshot_path"] = str(out_shot)
        return dom_data
    finally:
        if ws is not None:
            ws.close()
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except Exception:
                proc.kill()
        shutil.rmtree(temp_root, ignore_errors=True)


def _parse_inline_css(style_str: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (style_str or "").split(";"):
        if ":" not in part:
            continue
        k, v = part.split(":", 1)
        out[k.strip().lower()] = v.strip()
    return out


def _px_num(val: str | None) -> float | None:
    if not val:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", val)
    return float(m.group(0)) if m else None


class _StaticDOMParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.nodes: list[dict[str, Any]] = []
        self.stack: list[dict[str, Any]] = []
        self.title: str = ""
        self._in_title = False
        self._order = 0
        self.root_style: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attrs = {k: (v or "") for k, v in attrs_list}
        if t == "title":
            self._in_title = True
            return
        css = _parse_inline_css(attrs.get("style", ""))
        if t == "body":
            self.root_style = css
            return
        if t in ("html", "head", "meta", "link", "script", "style", "br"):
            return

        x = _px_num(css.get("left"))
        y = _px_num(css.get("top"))
        w = _px_num(css.get("width"))
        h = _px_num(css.get("height"))

        border_w = _px_num(css.get("border-width"))
        border_col = css.get("border-color")
        border_style = (css.get("border-style") or "").lower()
        side_widths = [0, 0, 0, 0]
        uniform_border = False
        if "border" in css and css["border"].lower() != "none":
            uniform_border = True
            for p in css["border"].split():
                pl = p.lower()
                if border_w is None and pl.endswith("px"):
                    border_w = _px_num(p)
                elif pl in ("solid", "dashed", "dotted", "double", "none") and not border_style:
                    border_style = pl
                elif border_col is None and (p.startswith("#") or pl.startswith("rgb")):
                    border_col = p
        for s_idx, side_key in enumerate(("border-top", "border-right", "border-bottom", "border-left")):
            if side_key in css and css[side_key].lower() != "none":
                sw_v = None
                for p in css[side_key].split():
                    pl = p.lower()
                    if sw_v is None and pl.endswith("px"):
                        sw_v = _px_num(p)
                    elif pl in ("solid", "dashed", "dotted") and not border_style:
                        border_style = pl
                    elif border_col is None and (p.startswith("#") or pl.startswith("rgb")):
                        border_col = p
                if sw_v is not None:
                    side_widths[s_idx] = max(0, int(round(sw_v)))
            if f"{side_key}-width" in css:
                sw_v = _px_num(css[f"{side_key}-width"])
                if sw_v is not None:
                    side_widths[s_idx] = max(0, int(round(sw_v)))

        bw = max(side_widths) if any(side_widths) else (int(round(border_w)) if border_w is not None else 0)
        if uniform_border and bw > 0 and not any(side_widths):
            side_widths = [bw, bw, bw, bw]

        pad_l = _px_num(css.get("padding-left"))
        pad_r = _px_num(css.get("padding-right"))
        if (pad_l is None or pad_r is None) and "padding" in css:
            pad_parts = [_px_num(tok) for tok in css["padding"].split()]
            pad_parts = [v for v in pad_parts if v is not None]
            if len(pad_parts) == 1:
                pad_l = pad_l if pad_l is not None else pad_parts[0]
                pad_r = pad_r if pad_r is not None else pad_parts[0]
            elif len(pad_parts) >= 2:
                pad_l = pad_l if pad_l is not None else pad_parts[min(3, len(pad_parts) - 1)]
                pad_r = pad_r if pad_r is not None else pad_parts[1]

        bg_css = css.get("background-color") or css.get("background")
        bg_img_css = css.get("background-image") or (bg_css if bg_css and "gradient(" in bg_css.lower() else "")
        has_grad = "gradient(" in (bg_css or "").lower() or "gradient(" in bg_img_css.lower()
        rad_vals = [
            parse_css_radius_px(css.get(rk), box_w=w, box_h=h)
            for rk in (
                "border-radius",
                "border-top-left-radius",
                "border-top-right-radius",
                "border-bottom-right-radius",
                "border-bottom-left-radius",
            )
            if rk in css
        ]
        rad_px = max((rv for rv in rad_vals if rv is not None), default=0)

        node = {
            "node_id": attrs.get("id") or f"static_{self._order}",
            "tag": t,
            "role": attrs.get("role", ""),
            "input_type": attrs.get("type", "").lower() if t == "input" else "",
            "id_attr": attrs.get("id", ""),
            "class_name": attrs.get("class", ""),
            "name": attrs.get("name") or attrs.get("aria-label") or "",
            "attrs": attrs,
            "depth": len(self.stack) + 1,
            "paint_order": self._order,
            "rect": {
                "x": x if x is not None else 0.0,
                "y": y if y is not None else 0.0,
                "width": w if w is not None else (120.0 if t in ("button", "input") else 0.0),
                "height": h if h is not None else (40.0 if t in ("button", "input") else 0.0),
            },
            "style": {
                "bg": bg_css,
                "bgImage": bg_img_css,
                "color": css.get("color"),
                "borderColor": border_col,
                "borderWidth": bw,
                "borderStyle": border_style,
                "borderSides": side_widths,
                "borderRadius": rad_px,
                "paddingLeft": int(round(pad_l or 0.0)),
                "paddingRight": int(round(pad_r or 0.0)),
                "accentColor": css.get("accent-color") or "",
                "fontSize": int(round(_px_num(css.get("font-size")) or 0.0)),
                "fontWeight": css.get("font-weight") or "",
                "textAlign": css.get("text-align") or "",
                "opacity": float(css.get("opacity", "1") or 1.0),
                "boxShadow": css.get("box-shadow") or "",
                "hasShadow": bool(css.get("box-shadow") and css.get("box-shadow") != "none"),
                "hasGradient": has_grad,
            },
            "direct_text": "",
            "full_text": "",
            "value": attrs.get("value", ""),
            "placeholder": attrs.get("placeholder", ""),
            "href": attrs.get("href", ""),
            "child_count": 0,
        }
        self._order += 1
        if self.stack:
            self.stack[-1]["child_count"] += 1
        self.nodes.append(node)
        if t not in ("input", "hr", "img"):
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
            return
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx]["tag"] == t:
                del self.stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        txt = re.sub(r"\s+", " ", data or "").strip()
        if not txt:
            return
        if self._in_title:
            self.title += txt
            return
        if self.stack:
            cur = self.stack[-1]
            cur["direct_text"] = (cur["direct_text"] + " " + txt).strip()
            cur["full_text"] = cur["direct_text"]


def collect_html_dom_static(
    html_text: str,
    *,
    viewport_width: int = 1024,
    viewport_height: int = 768,
) -> dict[str, Any]:
    """Static stdlib HTMLParser fallback when headless browser extraction is disabled or unavailable."""
    parser = _StaticDOMParser()
    parser.feed(html_text or "")
    parser.close()

    w = _px_num(parser.root_style.get("width")) or float(viewport_width)
    h = _px_num(parser.root_style.get("height")) or float(viewport_height)
    bg = normalize_color_to_hex(
        parser.root_style.get("background-color") or parser.root_style.get("background")
    )
    filtered = [
        n
        for n in parser.nodes
        if n["rect"]["width"] > 0 or n["rect"]["height"] > 0 or n["tag"] == "hr"
    ]
    return {
        "title": parser.title or "HTML Screen",
        "width": float(w),
        "height": float(h),
        "bg_color": bg,
        "nodes": filtered,
        "collector": "static_fallback",
    }
