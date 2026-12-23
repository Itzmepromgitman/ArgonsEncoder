from types import SimpleNamespace

from bot.func.encode import _completion_buttons, render_caption


def _stats(elapsed="01:23", speed="2.4x"):
    return SimpleNamespace(elapsed=elapsed, speed=speed)


def test_render_caption_reduced_shows_bar_saved_bytes_and_done_chips():
    cap = render_caption(
        file_name="movie.mkv",
        codec="libx265",
        resolution="720p",
        crf="24",
        preset="medium",
        stats=_stats(),
        original_size=100 * 1024 * 1024,
        file_size=40 * 1024 * 1024,
        bot_username="argons_bot",
    )
    assert "✅ Queue" in cap and "✅ Done" in cap
    assert "40%" in cap
    assert "Saved" in cap and "60.00 MB" in cap and "−60.0%" in cap
    assert "2.50×" in cap
    assert "⚡ <code>2.4x</code>" in cap
    assert len(cap) < 1024


def test_render_caption_expanded_warns_user():
    cap = render_caption(
        file_name="already_hevc.mp4",
        codec="libx264",
        resolution="1080p",
        crf="18",
        preset="slow",
        stats=_stats(speed="0x"),
        original_size=50 * 1024 * 1024,
        file_size=75 * 1024 * 1024,
        bot_username="argons_bot",
    )
    assert "Larger than source" in cap
    assert "+25.00 MB" in cap and "+50.0%" in cap
    assert "Compact 480p" in cap
    assert "0x" not in cap


def test_render_caption_handles_zero_and_escaping_and_long_name():
    long_name = "a" * 200 + "<script>&.mp4"
    cap = render_caption(
        file_name=long_name,
        codec="libsvtav1",
        resolution="480p",
        crf="32",
        preset="6",
        stats=_stats(speed="N/A"),
        original_size=0,
        file_size=10 * 1024 * 1024,
        bot_username="argons_bot",
        sample=True,
        variant_count=2,
        variant_index=1,
    )
    assert "Variant <code>1/2</code>" in cap
    assert "SAMPLE encode" in cap
    assert "<script>" not in cap
    assert len(cap) < 1024


def test_completion_buttons_adapt_when_larger_than_source():
    normal = _completion_buttons("argons_bot")
    normal_texts = [b.text for row in normal.inline_keyboard for b in row]
    assert "⚙️ Settings" in normal_texts
    assert "🌐 Web 1080p" in normal_texts
    assert "📦 Compact 480p" in normal_texts

    grown = _completion_buttons("argons_bot", larger_than_source=True)
    assert grown.inline_keyboard[0][0].text == "📦 Try Compact 480p"
    assert "preset_compact_480p" in grown.inline_keyboard[0][0].url

    no_name = _completion_buttons("")
    assert no_name.inline_keyboard[0][0].callback_data == "cb_open_settings"
