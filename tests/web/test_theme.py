"""The shared React shell persists its theme and tolerates blocked storage."""

from app.paths import PROJECT_ROOT


def test_theme_lives_in_the_shared_react_shell_and_supports_both_modes():
    shell = (PROJECT_ROOT / "frontend/src/PlatformApp.tsx").read_text(encoding="utf-8")
    entry = (PROJECT_ROOT / "frontend/src/main.tsx").read_text(encoding="utf-8")
    assert 'localStorage.getItem("frog-theme")' in entry
    assert 'localStorage.setItem("frog-theme", next)' in shell
    assert 'document.documentElement.dataset.theme = next' in shell
    assert 'theme === "dark" ? "Tema claro" : "Tema oscuro"' in shell
    assert "catch {" in shell
    assert "ReactDOM.createRoot" in entry
