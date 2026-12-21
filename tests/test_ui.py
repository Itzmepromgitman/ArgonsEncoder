import pytest

from bot.utils import ui
from bot.utils.ui import btn, progress_bar, relative_time_html, truncate


def test_progress_bar_is_clamped_and_stable_width():
    assert progress_bar(-20, 10) == "▱" * 10
    assert progress_bar(50, 10) == "▰" * 5 + "▱" * 5
    assert progress_bar(120, 10) == "▰" * 10
    assert len(progress_bar(37.5, 16)) == 16


def test_truncate_preserves_account_for_ellipsis():
    assert truncate("short", 10) == "short"
    assert truncate("1234567890", 5) == "1234…"


def test_btn_rejects_missing_action_and_bad_style():
    with pytest.raises(ValueError):
        btn("Dead button")
    with pytest.raises(ValueError):
        btn("Bad", "cb_ok", style="neon")


def test_btn_forwards_style_and_icon_only_when_supported(monkeypatch):
    captured = {}

    class _ModernButton:
        def __init__(self, text, callback_data=None, url=None, style=None, icon_custom_emoji_id=None):
            captured.update(
                text=text,
                callback_data=callback_data,
                url=url,
                style=style,
                icon_custom_emoji_id=icon_custom_emoji_id,
            )

    monkeypatch.setattr(ui, "InlineKeyboardButton", _ModernButton)
    monkeypatch.setattr(ui, "SUPPORTS_BUTTON_STYLE", True)
    monkeypatch.setattr(ui, "SUPPORTS_BUTTON_ICON_EMOJI", True)
    btn("Go", "cb_go", style="primary", icon_custom_emoji_id="12345")
    assert captured["style"] == "primary"
    assert captured["icon_custom_emoji_id"] == "12345"

    captured.clear()
    monkeypatch.setattr(ui, "SUPPORTS_BUTTON_STYLE", False)
    monkeypatch.setattr(ui, "SUPPORTS_BUTTON_ICON_EMOJI", False)
    btn("Go", "cb_go", style="danger", icon_custom_emoji_id="12345")
    assert captured["style"] is None
    assert captured["icon_custom_emoji_id"] is None


def test_relative_time_html_escapes_fallback():
    tag = relative_time_html(1700000000.4, "in <5m>", fmt="r")
    assert tag == '<tg-time unix="1700000000" format="r">in &lt;5m&gt;</tg-time>'
