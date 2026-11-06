# Frontend visual direction

Use a quiet workspace layout with clear typography and alignment. Reference:
[Linear's UI redesign](https://linear.app/now/how-we-redesigned-the-linear-ui),
which prioritizes lower visual noise and stronger navigation hierarchy.
Adapt the principles to Frog's existing components and accessibility behavior.

- Present executions and history as rows separated by subtle
  lines. Keep titles, descriptions and controls aligned across rows.
- Keep repository analysis actions as cards in a three-column grid on desktop
  and a single column below 1050 px, with their original numbering and controls.
- Use cards for distinct interaction surfaces, such as analysis actions, the graph,
  a form, a dialog or a detail panel. Avoid unnecessary nested decorative boxes.
- Use opaque backgrounds for forms, dialogs, menus and details. Use `--surface`
  for the container, `--surface-inset` for fields, `--ink` for content and
  `--line`/`--line-strong` for boundaries. Test both themes.
- Keep routine navigation and status indicators flat. Active state should use
  the existing neutral surface; reserve green for Frog identity and status.
- Keep the existing animated line background outside Documentation, including
  its static pattern on touch devices and reduced-motion behavior. Forms and
  panels must stay opaque over the background.
- Avoid gradients on counters and elevation on
  ordinary row hover. Hover and keyboard focus must remain recognizable.
- Use modest corner radii for bounded surfaces; use separators and spacing for
  regular content. Keep the existing system font stack and component sizing.
- Configuration should fill the available content column, with a 240 px section
  menu on desktop and horizontal section tabs below 1200 px. Use 14 px field text,
  12 px helper text, 44 px primary controls and clear section headings. Avoid a
  narrow centered form or shrinking all content to fit a large screen.
- On mobile, stack row/card actions below their description and allow headings to
  wrap. Keep forms and scrollable controls inside the viewport.
- Preserve controls, labels, keyboard navigation, loading/error feedback,
  reduced-motion behavior, report readability and log access when styling.

Ownership stays in the existing stylesheets: platform tokens and navigation in
`app/web/ui/platform.css`, execution/evaluation surfaces in `dashboard.css`,
repository actions and reports in `repositories.css`, setup in
`frontend/src/styles.css`, and execution layouts in `runs-views.css`.
Do not introduce a second theme layer or a new UI dependency for these rules.
