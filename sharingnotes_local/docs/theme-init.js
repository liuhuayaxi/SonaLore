// Shared by every HTML entry point. Run before its styles or deferred modules.
(() => {
  // The reader's course bar floats and starts closed. A page that opts in
  // (theme-init.js?reader=1) and opens on ?note= paints that state on its
  // first frame, before the modules that own the layout have loaded.
  const script = document.currentScript?.src;
  const query = new URLSearchParams(location.search);
  if (script && new URL(script).searchParams.has("reader") && (query.has("note") || query.has("assignment"))) {
    document.documentElement.dataset.navOverlay = "true";
    document.documentElement.dataset.leftCollapsed = "true";
  }
})();
(() => {
  const key = "sharingnotes.appearance.v1";
  const accountPrefix = "shared-course-notes.account.v2.";
  const themes = ["paper", "sepia", "dark"];
  const labels = ["白纸", "暖纸", "纯黑"];
  const colors = { paper: "#f7f8f5", sepia: "#f1ede2", dark: "#000000" };
  const root = document.documentElement;
  const system = matchMedia("(prefers-color-scheme: dark)");
  const valid = (theme) => themes.includes(theme);
  let remembered;

  function render(theme) {
    root.dataset.theme = theme;
    const scheme = theme === "dark" ? "dark" : "light";
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) meta.content = scheme;
    const tint = document.querySelector('meta[name="theme-color"]');
    if (tint) tint.content = colors[theme];
    for (const button of document.querySelectorAll("#theme-button,#auth-theme,#connections-theme")) {
      button.setAttribute("aria-label", "切换阅读配色，当前" + labels[themes.indexOf(theme)]);
    }
    return theme;
  }

  function store(theme, explicit) {
    remembered = { theme, explicit };
    try { localStorage.setItem(key, JSON.stringify(remembered)); } catch {}
    return render(theme);
  }

  const apply = () => render(remembered?.theme || (system.matches ? "dark" : "paper"));
  const preference = {
    apply,
    get current() { return root.dataset.theme; },
    choose: (theme) => valid(theme) ? store(theme, true) : apply(),
    adopt: (theme) => valid(theme) && !remembered?.explicit ? store(theme, false) : apply(),
    next: () => themes[(themes.indexOf(root.dataset.theme) + 1) % themes.length],
  };

  try {
    const saved = JSON.parse(localStorage.getItem(key) || "null");
    if (valid(saved?.theme)) remembered = saved;
    if (!remembered) {
      // Migrate an existing browser preference when it has one unambiguous
      // account snapshot. No account data is used to grant access.
      const snapshots = Object.keys(localStorage).filter((name) => name.startsWith(accountPrefix) && name.endsWith(".snapshot"));
      if (snapshots.length === 1) {
        const savedAccount = JSON.parse(localStorage.getItem(snapshots[0]) || "null");
        const reading = savedAccount?.items?.find((item) => item.kind === "preference" && item.key === "reading");
        if (valid(reading?.value?.theme)) store(reading.value.theme, false);
      }
    }
  } catch {}
  window.sharingNotesTheme = preference;
  apply();
  system.addEventListener("change", () => { if (!remembered) apply(); });
  window.addEventListener("pageshow", apply);
  window.addEventListener("storage", (event) => {
    if (event.key !== key && event.key !== null) return;
    try {
      const value = JSON.parse(localStorage.getItem(key) || "null");
      remembered = valid(value?.theme) ? value : undefined;
      apply();
    } catch {}
  });
})();
