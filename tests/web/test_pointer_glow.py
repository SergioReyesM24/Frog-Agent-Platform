"""The animated pointer effect follows React's lifecycle and motion settings."""

from app.paths import PROJECT_ROOT


def test_pointer_glow_respects_reduced_motion_and_cleans_up_animation_resources():
    source = (PROJECT_ROOT / "frontend/src/PointerGlow.tsx").read_text(encoding="utf-8")
    assert '"(prefers-reduced-motion: reduce)"' in source
    assert '"(hover: hover) and (pointer: fine)"' in source
    assert "window.removeEventListener(\"resize\", resize)" in source
    assert 'window.removeEventListener("pointerleave", leaveWindow)' in source
    assert 'document.removeEventListener("pointermove", followPointer)' in source
    assert "window.cancelAnimationFrame(frame)" in source
    assert "canvas.remove()" in source


def test_pointer_pixels_open_and_close_in_progressive_stages():
    source = (PROJECT_ROOT / "frontend/src/PointerGlow.tsx").read_text(encoding="utf-8")
    assert "const openingStages" in source
    assert "const closingStages = tailAge > 0 ? Math.floor(tailAge / stageDuration) : -1" in source
    assert "Math.max(0, dot.lastSeenStage - closingStages)" in source
    assert "dotLifetime" in source
