// Sets the theme before first paint, the way the terminal's appearance setting does (motion.js applyAppearance):
// the stored "desk.appearance" (system, light or dark), dark when nothing is stored.
(function () {
  var mode = 'dark';
  try { mode = localStorage.getItem('desk.appearance') || 'dark'; } catch (e) { /* private window: dark */ }
  var dark = !window.matchMedia || window.matchMedia('(prefers-color-scheme: dark)').matches;
  var theme = mode === 'light' ? 'light' : mode === 'system' && !dark ? 'light' : 'dark';
  document.documentElement.dataset.theme = theme;
  document.documentElement.style.colorScheme = theme;
})();
