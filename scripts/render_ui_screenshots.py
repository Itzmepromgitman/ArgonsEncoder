#!/usr/bin/env python3
"""Render authentic Telegram Dark-mode UI screenshots from the bot's real UI builders.

Runs completely offline using stubbed Pyrofork/Motor/dotenv bindings and captures
2x Retina PNG screenshots via Playwright + headless Chromium.
"""

from __future__ import annotations

import argparse
import html
import importlib
import json
import os
import re
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _install_offline_stubs() -> None:
    os.environ.setdefault("TG_BOT_TOKEN", "test")
    os.environ.setdefault("APP_ID", "1")
    os.environ.setdefault("API_HASH", "test")
    os.environ.setdefault("DATABASE_URL", "mongodb://localhost:27017")
    os.environ.setdefault("OWNER_ID", "1")

    if "dotenv" not in sys.modules:
        dotenv_mod = types.ModuleType("dotenv")
        dotenv_mod.load_dotenv = lambda *a, **k: False
        sys.modules["dotenv"] = dotenv_mod

    if "pyrogram" not in sys.modules:
        pyro = types.ModuleType("pyrogram")

        class _Filter:
            def __and__(self, other): return self
            def __or__(self, other): return self
            def __invert__(self): return self

        class _Filters:
            private = _Filter()
            document = _Filter()
            video = _Filter()
            @staticmethod
            def command(*a, **k): return _Filter()
            @staticmethod
            def regex(*a, **k): return _Filter()
            @staticmethod
            def user(*a, **k): return _Filter()

        class _Client:
            @staticmethod
            def on_message(*a, **k): return lambda fn: fn
            @staticmethod
            def on_callback_query(*a, **k): return lambda fn: fn

        pyro.Client = _Client
        pyro.filters = _Filters
        sys.modules["pyrogram"] = pyro

        errors = types.ModuleType("pyrogram.errors")
        errors.MessageNotModified = type("MessageNotModified", (Exception,), {})
        errors.FloodWait = type("FloodWait", (Exception,), {"value": 1})
        sys.modules["pyrogram.errors"] = errors

        ptypes = types.ModuleType("pyrogram.types")

        class InlineKeyboardButton:
            def __init__(self, text, callback_data=None, url=None, style=None, icon_custom_emoji_id=None, **kw):
                self.text = text
                self.callback_data = callback_data
                self.url = url
                self.style = style
                self.icon_custom_emoji_id = icon_custom_emoji_id

        class InlineKeyboardMarkup:
            def __init__(self, inline_keyboard):
                self.inline_keyboard = inline_keyboard

        ptypes.InlineKeyboardButton = InlineKeyboardButton
        ptypes.InlineKeyboardMarkup = InlineKeyboardMarkup
        ptypes.CallbackQuery = type("CallbackQuery", (), {})
        ptypes.Message = type("Message", (), {})
        ptypes.InputMediaPhoto = type("InputMediaPhoto", (), {})
        sys.modules["pyrogram.types"] = ptypes

    for mod_name, attrs in {
        "motor": {},
        "motor.motor_asyncio": {"AsyncIOMotorClient": object},
        "aiohttp": {"ClientSession": object},
        "psutil": {
            "cpu_percent": lambda *a, **k: 74.0,
            "virtual_memory": lambda: types.SimpleNamespace(percent=42.0),
            "disk_usage": lambda *a, **k: types.SimpleNamespace(percent=31.0, free=58 * 1024**3),
            "Process": lambda *a, **k: types.SimpleNamespace(children=lambda recursive=True: []),
        },
        "database": {
            "add_user": lambda *a, **k: None,
            "count_users": lambda *a, **k: 0,
            "forget_user_data": lambda *a, **k: None,
            "get_stats": lambda *a, **k: {},
            "get_user_settings": lambda *a, **k: {},
            "update_user_settings": lambda *a, **k: None,
            "present_user": lambda *a, **k: True,
            "is_user_tombstoned": lambda *a, **k: False,
            "tombstone_state": lambda *a, **k: "no",
            "get_variable": lambda *a, **k: None,
            "get_variable_strict": lambda *a, **k: None,
            "set_variable": lambda *a, **k: None,
            "del_user": lambda *a, **k: None,
        },
        "bot.decorator": {
            "is_banned": lambda *a, **k: False,
            "is_admin": lambda *a, **k: True,
            "task": lambda fn: fn,
        },
    }.items():
        if mod_name not in sys.modules:
            m = types.ModuleType(mod_name)
            for k, v in attrs.items():
                setattr(m, k, v)
            if mod_name == "database":
                m.__getattr__ = lambda _name: (lambda *a, **k: None)
            sys.modules[mod_name] = m


def _build_screens() -> list[dict]:
    _install_offline_stubs()
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "tests"))

    from ui_snapshot_utils import build_surface, serialize_markup
    from plugins import start as start_mod
    from bot.utils.ui import btn, close_btn, progress_bar, refresh_btn

    screens: list[dict] = []

    # 1. /start Home Menu (live code)
    screens.append({
        "id": "01_start_menu",
        "title": "/start — Home Menu",
        "caption": "Updated row hierarchy: Settings (primary) + Queue → Quick profiles → Status/Stats → Guide/Help → About/Close",
        "command": "/start",
        "time": "15:40",
        "text": start_mod.START_TEXT.strip(),
        "rows": serialize_markup(start_mod._main_menu_buttons()),
    })

    # 2. /settings Menu (live snapshot builder)
    txt, rows = build_surface("settings_menu")
    screens.append({
        "id": "02_settings_menu",
        "title": "/settings — Encoding Settings",
        "caption": "Grouped profile summary blockquotes with instant-save hint and clean 2-column navigation",
        "command": "/settings",
        "time": "15:40",
        "text": txt,
        "rows": rows,
    })

    # 3. Presets Menu (live snapshot builder)
    txt, rows = build_surface("presets_menu")
    screens.append({
        "id": "03_presets_menu",
        "title": "Presets — Saved & Built-in",
        "caption": "One-tap preset selection with save/delete controls",
        "command": "/settings → Presets",
        "time": "15:41",
        "text": txt,
        "rows": rows,
    })

    # 4. Live Encode Progress (live snapshot builder)
    txt, rows = build_surface("encode_progress")
    screens.append({
        "id": "04_encode_progress",
        "title": "Live Encode Progress",
        "caption": "Stage chips, 20-char bar, speed/ETA/FPS metrics, estimate range, and styled Pause/Cancel controls",
        "command": "clip.mp4",
        "time": "15:42",
        "text": txt,
        "rows": rows,
    })

    # 5. Transfer Progress (live snapshot builder)
    txt, rows = build_surface("transfer_progress")
    screens.append({
        "id": "05_transfer_progress",
        "title": "Download Transfer Card",
        "caption": "Unified transfer card grammar with danger-styled Cancel button",
        "command": "clip.mp4",
        "time": "15:41",
        "text": txt,
        "rows": rows,
    })

    # 6. /status Card (mirrors plugins/queue.py _status_card with new mini load bars)
    running_lines = (
        f"🎬 <code>episode_04_final.mkv</code>\n"
        f"   <code>{progress_bar(68.0, width=8)}</code> <b>68%</b>\n"
        f"⏸️ <code>trailer_4k_remux.mp4</code>\n"
        f"   <code>{progress_bar(24.0, width=8)}</code> <b>24%</b>"
    )
    load_block = (
        f"🖥 CPU  <code>{progress_bar(74.0, width=10)}</code> <code>74%</code>\n"
        f"🧠 RAM  <code>{progress_bar(42.0, width=10)}</code> <code>42%</code>\n"
        f"💾 Disk <code>{progress_bar(31.0, width=10)}</code> <code>31%</code> · 58.4 GB free"
    )
    status_text = (
        "📊 <b>Fleet live status</b>\n"
        "<blockquote>🎬 Encoding: <code>2</code> · ⏳ Queued: <code>3</code>\n"
        "📤 Uploading: <code>1</code> · Wait: <code>0</code>\n"
        "⏱ Uptime: <code>4h 12m</code></blockquote>\n"
        f"<blockquote>{running_lines}</blockquote>\n"
        f"<blockquote>{load_block}</blockquote>"
    )
    status_rows = serialize_markup(
        importlib.import_module("pyrogram.types").InlineKeyboardMarkup([
            [refresh_btn("st_refresh"), btn("🏠 Home", "cb_start"), close_btn()]
        ])
    )
    screens.append({
        "id": "06_status_card",
        "title": "/status — Live Load Meters",
        "caption": "NEW: Visual progress bars for active jobs and CPU / RAM / Disk utilization",
        "command": "/status",
        "time": "15:43",
        "text": status_text,
        "rows": status_rows,
    })

    return screens


def _tg_html_to_dom(raw: str) -> str:
    # Telegram HTML supports <b>, <i>, <code>, <pre>, <a>, <blockquote>, <blockquote expandable>
    out = raw.replace("\n", "<br>")
    out = re.sub(
        r"<blockquote\s+expandable>",
        '<blockquote class="expandable">',
        out,
    )
    return out


PAGE_CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Liberation Sans", "DejaVu Sans", Arial, sans-serif, "Noto Color Emoji", "Apple Color Emoji";
  background: #0b141e;
  color: #f5f5f5;
  padding: 24px;
}
.phone-frame {
  width: 440px;
  background: #0e1621;
  border-radius: 18px;
  overflow: hidden;
  border: 1px solid #223040;
  box-shadow: 0 20px 60px rgba(0, 0, 0, 0.55);
}
.tg-header {
  background: #17212b;
  padding: 12px 16px;
  display: flex;
  align-items: center;
  gap: 12px;
  border-bottom: 1px solid #0b121a;
}
.avatar {
  width: 38px;
  height: 38px;
  border-radius: 50%;
  background: linear-gradient(135deg, #2aabee, #7c5cff);
  display: flex;
  align-items: center;
  justify-content: center;
  font-weight: 700;
  font-size: 16px;
  color: #fff;
}
.header-meta .name { font-size: 15px; font-weight: 600; color: #f5f5f5; }
.header-meta .sub { font-size: 12px; color: #6c8093; }
.chat-area {
  padding: 16px 14px 18px;
  background:
    radial-gradient(circle at 20% 20%, rgba(42,171,238,0.06), transparent 45%),
    radial-gradient(circle at 80% 70%, rgba(124,92,255,0.06), transparent 45%),
    #0e1621;
}
.user-cmd-row {
  display: flex;
  justify-content: flex-end;
  margin-bottom: 10px;
}
.user-bubble {
  background: #2b5278;
  color: #fff;
  font-size: 13px;
  padding: 6px 12px;
  border-radius: 12px 12px 4px 12px;
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.user-bubble .ts { font-size: 10px; color: rgba(255,255,255,0.65); }
.bot-bubble {
  background: #182533;
  color: #eef3f8;
  font-size: 13.5px;
  line-height: 1.45;
  padding: 10px 12px 8px;
  border-radius: 12px 12px 12px 4px;
  word-wrap: break-word;
  position: relative;
}
.bot-bubble b { font-weight: 600; color: #ffffff; }
.bot-bubble i { color: #9eb3c6; }
.bot-bubble a { color: #64b5f6; text-decoration: none; }
.bot-bubble code {
  font-family: "JetBrains Mono", "DejaVu Sans Mono", ui-monospace, monospace;
  font-size: 12px;
  background: rgba(110, 168, 254, 0.14);
  color: #8cc4ff;
  padding: 1px 4px;
  border-radius: 4px;
}
.bot-bubble blockquote {
  margin: 6px 0;
  padding: 6px 10px;
  background: rgba(42, 171, 238, 0.08);
  border-left: 3px solid #3c8fd6;
  border-radius: 4px 8px 8px 4px;
  font-size: 12.8px;
}
.bot-bubble blockquote.expandable {
  border-left-color: #6b7f93;
}
.msg-time {
  text-align: right;
  font-size: 10.5px;
  color: #6c8093;
  margin-top: 4px;
}
.kb {
  margin-top: 6px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.kb-row {
  display: flex;
  gap: 4px;
}
.kb-btn {
  flex: 1;
  background: rgba(42, 58, 74, 0.88);
  color: #eaf2fa;
  font-size: 12.8px;
  font-weight: 500;
  text-align: center;
  padding: 9px 6px;
  border-radius: 8px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.kb-btn.style-primary { background: #2d74b8; color: #fff; }
.kb-btn.style-success { background: #2b7a4b; color: #fff; }
.kb-btn.style-danger  { background: #a83c3c; color: #fff; }

/* Gallery layout */
.gallery-header {
  max-width: 1400px;
  margin: 0 auto 22px;
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 10px;
  border-bottom: 1px solid #1f2e3d;
  padding-bottom: 14px;
}
.gallery-header h1 { font-size: 22px; font-weight: 700; }
.gallery-header .meta { font-size: 13px; color: #7e95ab; }
.grid {
  max-width: 1400px;
  margin: 0 auto;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(440px, 1fr));
  gap: 24px;
  align-items: start;
}
.card-wrap {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.card-label {
  font-size: 14px;
  font-weight: 600;
  color: #d6e4f0;
}
.card-caption {
  font-size: 12px;
  color: #7d93a8;
  margin-top: -4px;
}
"""


def _render_bubble_html(screen: dict) -> str:
    rows_html = []
    for row in screen["rows"]:
        btns = []
        for cell in row:
            cls = "kb-btn"
            style = cell.get("style")
            if style in ("primary", "success", "danger"):
                cls += f" style-{style}"
            btns.append(f'<div class="{cls}">{html.escape(cell["text"])}</div>')
        rows_html.append(f'<div class="kb-row">{"".join(btns)}</div>')

    return f"""
    <div class="phone-frame" id="{screen['id']}">
      <div class="tg-header">
        <div class="avatar">A</div>
        <div class="header-meta">
          <div class="name">Argon's Encoder</div>
          <div class="sub">bot · Bot API 9.4/9.5 UI</div>
        </div>
      </div>
      <div class="chat-area">
        <div class="user-cmd-row">
          <div class="user-bubble">
            <span>{html.escape(screen['command'])}</span>
            <span class="ts">{screen['time']}</span>
          </div>
        </div>
        <div class="bot-bubble">
          {_tg_html_to_dom(screen['text'])}
          <div class="msg-time">{screen['time']}</div>
        </div>
        <div class="kb">{"".join(rows_html)}</div>
      </div>
    </div>
    """


def render_gallery_html(screens: list[dict]) -> str:
    cards = []
    for s in screens:
        cards.append(
            f"""
            <div class="card-wrap">
              <div class="card-label">{html.escape(s['title'])}</div>
              <div class="card-caption">{html.escape(s['caption'])}</div>
              {_render_bubble_html(s)}
            </div>
            """
        )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>ArgonsEncoder — Live Telegram UI Preview</title>
<style>{PAGE_CSS}</style>
</head>
<body>
  <div class="gallery-header">
    <h1>Argon's Encoder — Telegram UI Preview</h1>
    <div class="meta">Rendered directly from live bot UI builders · Bot API 9.4 button styles · 6 surfaces</div>
  </div>
  <div class="grid">{"".join(cards)}</div>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="Render Telegram UI screenshots.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=ROOT / "docs" / "screenshots",
    )
    parser.add_argument("--html-out", type=Path, default=None)
    args = parser.parse_args()

    screens = _build_screens()
    gallery_html = render_gallery_html(screens)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    html_path = args.html_out or (args.out_dir / "gallery.html")
    html_path.write_text(gallery_html, encoding="utf-8")

    from playwright.sync_api import sync_playwright

    chrome_path = "/usr/bin/google-chrome"
    with sync_playwright() as p:
        launch_kwargs = {"headless": True}
        if os.path.exists(chrome_path):
            launch_kwargs["executable_path"] = chrome_path
        browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page(viewport={"width": 1480, "height": 1200}, device_scale_factor=2)
        page.set_content(gallery_html, wait_until="load")
        page.wait_for_timeout(150)

        # Full overview gallery screenshot
        page.screenshot(path=str(args.out_dir / "ui_overview.png"), full_page=True)

        # Individual screen captures
        for s in screens:
            loc = page.locator(f'[id="{s["id"]}"]')
            loc.screenshot(path=str(args.out_dir / f"{s['id']}.png"))

        browser.close()

    manifest = [s["id"] + ".png" for s in screens] + ["ui_overview.png"]
    print(f"Rendered {len(manifest)} screenshots into {args.out_dir}:")
    for name in manifest:
        size_kb = (args.out_dir / name).stat().st_size / 1024
        print(f"  - {name} ({size_kb:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
