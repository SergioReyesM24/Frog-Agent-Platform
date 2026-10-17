// Apply the saved palette before styles load to avoid flashing the other theme.
(() => {
  const preferenceKey = "frog-theme";
  let theme = "light";
  try {
    if (localStorage.getItem(preferenceKey) === "dark") theme = "dark";
  } catch {
    // Theme switching also works when browser storage is unavailable.
  }
  document.documentElement.dataset.theme = theme;

  document.addEventListener("DOMContentLoaded", () => {
    const button = document.getElementById("theme-toggle");
    const label = document.getElementById("theme-label");
    const themeColor = document.querySelector('meta[name="theme-color"]');
    function render() {
      const dark = theme === "dark";
      document.documentElement.dataset.theme = theme;
      label.textContent = dark ? "Tema claro" : "Tema oscuro";
      button.setAttribute("aria-label", dark ? "Activar tema claro" : "Activar tema oscuro");
      button.setAttribute("aria-pressed", String(dark));
      themeColor?.setAttribute("content", dark ? "#0e0e0e" : "#f7f7f7");
    }
    button.addEventListener("click", () => {
      theme = theme === "dark" ? "light" : "dark";
      try {
        localStorage.setItem(preferenceKey, theme);
      } catch {
        // Keep the current page usable without persisting the preference.
      }
      render();
    });
    render();
  });
})();
