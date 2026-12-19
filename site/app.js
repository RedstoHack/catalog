"use strict";

/* Apps catalog: data comes from data/apps.json, which scripts/sync.py keeps up to date. */

const root = document.getElementById("app");
const footer = document.getElementById("footer");
const brand = document.getElementById("brand");
const langBtn = document.getElementById("lang-btn");
const themeBtn = document.getElementById("theme-btn");
const ghLink = document.getElementById("gh-link");

let DATA = null;

/* ───── UI strings ───── */

const I18N = {
  ru: {
    title: "Каталог приложений",
    choose: "Выберите раздел",
    sections: "Разделы",
    apps: "Приложения",
    library: "Вся библиотека",
    openReleases: "Открыть в Releases на GitHub →",
    empty: "Пока пусто",
    emptyCategory: "В этом разделе пока нет приложений.",
    repo: "Репозиторий",
    releasePage: "Страница релиза",
    screenshots: "Скриншоты",
    download: "Скачать",
    noFiles: "В последнем релизе нет файлов для скачивания. Загляни на страницу релиза.",
    notFound: "Такой страницы нет.",
    home: "← На главную",
    updated: "Обновлено",
    loadError: "Не удалось загрузить список приложений",
    nav: "Навигация",
    toLight: "Светлая тема",
    toDark: "Тёмная тема",
    langTitle: "Switch to English",
    units: ["Б", "КБ", "МБ", "ГБ"],
    count: ["приложение", "приложения", "приложений"],
    shot: "Скриншот",
  },
  en: {
    title: "Apps catalog",
    choose: "Choose a section",
    sections: "Sections",
    apps: "Apps",
    library: "Whole library",
    openReleases: "Open in GitHub Releases →",
    empty: "Nothing here yet",
    emptyCategory: "There are no apps in this section yet.",
    repo: "Repository",
    releasePage: "Release page",
    screenshots: "Screenshots",
    download: "Download",
    noFiles: "The latest release has no downloadable files. Check the release page.",
    notFound: "Page not found.",
    home: "← Home",
    updated: "Updated",
    loadError: "Could not load the app list",
    nav: "Navigation",
    toLight: "Light theme",
    toDark: "Dark theme",
    langTitle: "Переключить на русский",
    units: ["B", "KB", "MB", "GB"],
    count: ["app", "apps", "apps"],
    shot: "Screenshot",
  },
};

let lang = document.documentElement.lang === "ru" ? "ru" : "en";
let theme = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
const t = (key) => I18N[lang][key];

function store(key, value) {
  try { localStorage.setItem(key, value); } catch { /* private mode - fine */ }
}
function hasStored(key) {
  try { return localStorage.getItem(key) !== null; } catch { return false; }
}

/* ───── helpers ───── */

// Build DOM without innerHTML so text from third-party repositories cannot inject markup.
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value == null || value === false) continue;
    if (value === true) node.setAttribute(key, "");
    else if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child == null || child === false) continue;
    node.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return node;
}

// Replace the page content; arrays are flattened and null/false values skipped.
function show(...nodes) {
  root.replaceChildren(...nodes.flat().filter((n) => n != null && n !== false));
}

const SVG_NS = "http://www.w3.org/2000/svg";
function svg(paths, { viewBox, stroke = false }) {
  const s = document.createElementNS(SVG_NS, "svg");
  s.setAttribute("viewBox", viewBox);
  s.setAttribute("aria-hidden", "true");
  if (stroke) s.setAttribute("class", "stroke");
  for (const d of paths) {
    const p = document.createElementNS(SVG_NS, "path");
    p.setAttribute("d", d);
    s.append(p);
  }
  return s;
}

const ICONS = {
  github: () => svg(["M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"],
    { viewBox: "0 0 16 16" }),
  moon: () => svg(["M21 12.8A9 9 0 1111.2 3a7 7 0 009.8 9.8z"], { viewBox: "0 0 24 24", stroke: true }),
  sun: () => svg(["M12 8a4 4 0 100 8 4 4 0 000-8z",
    "M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"],
    { viewBox: "0 0 24 24", stroke: true }),
};

function safeUrl(url) {
  try {
    const u = new URL(url, location.href);
    return u.protocol === "https:" || u.protocol === "http:" ? u.href : "#";
  } catch {
    return "#";
  }
}

// Path to a local asset (apps/Name/icon.png), safe for spaces and non-ASCII characters.
const assetPath = (p) => p.split("/").map(encodeURIComponent).join("/");

function fmtSize(bytes) {
  const units = t("units");
  let n = bytes, i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return `${i === 0 ? n : n.toFixed(1)} ${units[i]}`;
}

function fmtDate(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d) ? "" : d.toLocaleDateString(lang === "ru" ? "ru-RU" : "en-US",
    { year: "numeric", month: "long", day: "numeric" });
}

function plural(n) {
  if (lang === "en") return t("count")[n === 1 ? 0 : 1];
  const a = Math.abs(n) % 100, b = a % 10;
  if (a > 10 && a < 20) return t("count")[2];
  if (b > 1 && b < 5) return t("count")[1];
  if (b === 1) return t("count")[0];
  return t("count")[2];
}

const countLabel = (n) => n === 0 ? t("empty") : `${n} ${plural(n)}`;

const catTitle = (c) => (lang === "ru" && c.title_ru) || c.title;
const catDesc = (c) => (lang === "ru" ? c.description_ru : c.description) || c.description || "";

function placeholder(app, big) {
  return el("div", { class: "icon-ph" + (big ? " big" : ""), "aria-hidden": "true" },
    (app.name || "?").trim().charAt(0).toUpperCase());
}

function icon(app, big = false) {
  if (!app.icon) return placeholder(app, big);
  const img = el("img", {
    class: "icon" + (big ? " big" : ""),
    src: assetPath(app.icon),
    alt: "",
    loading: "lazy",
  });
  img.addEventListener("error", () => img.replaceWith(placeholder(app, big)));
  return img;
}

function crumbs(...items) {
  const nodes = [];
  items.forEach((item, i) => {
    if (i) nodes.push(el("span", { class: "sep" }, "›"));
    nodes.push(item.href ? el("a", { href: item.href }, item.text) : el("span", {}, item.text));
  });
  return el("nav", { class: "crumbs", "aria-label": t("nav") }, nodes);
}

/* ───── screenshot lightbox ───── */

const lightbox = el("div", { class: "lightbox", hidden: true, role: "dialog", "aria-modal": "true" });
lightbox.addEventListener("click", closeLightbox);
document.body.append(lightbox);

function openLightbox(src) {
  lightbox.replaceChildren(el("img", { src, alt: t("shot") }));
  lightbox.hidden = false;
}
function closeLightbox() { lightbox.hidden = true; lightbox.replaceChildren(); }
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeLightbox(); });

/* ───── views ───── */

function libraryBlock() {
  const lib = DATA.library;
  if (!lib) return null;
  const links = (lib.archives || []).map((a) =>
    el("a", { class: "file", href: safeUrl(a.url || lib.url), rel: "noopener" },
      el("span", { class: "fname" }, a.name),
      el("span", { class: "fsize" }, fmtSize(a.size))));
  return el("section", { class: "library", id: "library" },
    el("h2", {}, t("library")),
    el("div", { class: "files" }, links),
    lib.url ? el("div", { class: "btns" },
      el("a", { class: "btn", href: safeUrl(lib.url), rel: "noopener" }, t("openReleases"))) : null);
}

function viewHome() {
  document.title = t("title");
  const cards = DATA.categories.map((c) =>
    el("a", { class: "card", href: `#/c/${encodeURIComponent(c.id)}` },
      el("div", { class: "emoji" }, c.icon || "📦"),
      el("h3", {}, catTitle(c)),
      catDesc(c) ? el("p", {}, catDesc(c)) : null,
      el("span", { class: "count" }, countLabel(c.count))));
  show(
    el("section", { class: "hero" },
      el("h1", {}, t("title")),
      el("p", {}, t("choose"))),
    el("div", { class: "grid" }, cards),
    libraryBlock());
}

function viewCategory(id) {
  const cat = DATA.categories.find((c) => c.id === id);
  if (!cat) return viewNotFound();
  document.title = `${catTitle(cat)} — ${t("title")}`;
  const apps = DATA.apps.filter((a) => a.category === id);
  const rows = apps.map((a) =>
    el("a", { class: "row", href: `#/a/${encodeURIComponent(a.id)}` },
      icon(a),
      el("div", { class: "info" },
        el("div", { class: "name" }, a.name),
        a.description ? el("div", { class: "desc" }, a.description) : null),
      a.version ? el("span", { class: "badge", title: a.version }, a.version) : null));
  show(
    crumbs({ href: "#/", text: t("sections") }, { text: catTitle(cat) }),
    el("h1", {}, `${cat.icon || ""} ${catTitle(cat)}`.trim()),
    el("div", { class: "list", style: "margin-top:20px" },
      rows.length ? rows : el("p", { class: "note" }, t("emptyCategory"))));
}

function viewApp(id) {
  const app = DATA.apps.find((a) => a.id === id);
  if (!app) return viewNotFound();
  const cat = DATA.categories.find((c) => c.id === app.category);
  document.title = `${app.name} — ${t("title")}`;

  const meta = [app.version, fmtDate(app.published_at)].filter(Boolean).join(" · ");

  const shots = (app.screenshots || []).length
    ? [el("h2", {}, t("screenshots")),
       el("div", { class: "shots" }, app.screenshots.map((s) => {
         const src = assetPath(s);
         return el("img", { src, alt: `${t("shot")} ${app.name}`, loading: "lazy", onclick: () => openLightbox(src) });
       }))]
    : [];

  const files = (app.assets || []).length
    ? el("div", { class: "files" }, app.assets.map((a) =>
        el("a", { class: "file", href: safeUrl(a.url), rel: "noopener" },
          el("span", { class: "fname" }, a.name),
          el("span", { class: "fsize" }, a.size ? fmtSize(a.size) : ""))))
    : el("p", { class: "note" }, t("noFiles"));

  show(
    crumbs({ href: "#/", text: t("sections") },
           cat ? { href: `#/c/${encodeURIComponent(cat.id)}`, text: catTitle(cat) } : { text: t("apps") },
           { text: app.name }),
    el("div", { class: "app-head" },
      icon(app, true),
      el("div", {},
        el("h1", {}, app.name),
        meta ? el("div", { class: "app-meta" }, meta) : null)),
    app.description ? el("p", { class: "app-desc" }, app.description) : null,
    el("div", { class: "btns" },
      el("a", { class: "btn", href: safeUrl(app.repo_url), rel: "noopener" }, t("repo")),
      el("a", { class: "btn", href: safeUrl(app.release_url), rel: "noopener" }, t("releasePage"))),
    shots,
    el("h2", {}, app.version ? `${t("download")} ${app.version}` : t("download")),
    files);
}

function viewNotFound() {
  document.title = t("title");
  show(
    el("p", { class: "note center" }, t("notFound")),
    el("p", { class: "center" }, el("a", { href: "#/" }, t("home"))));
}

/* ───── router ───── */

function render(scroll = true) {
  if (!DATA) return;
  closeLightbox();
  const hash = location.hash.replace(/^#\/?/, "");
  const [kind, ...rest] = hash.split("/");
  let arg = rest.join("/");
  try { arg = decodeURIComponent(arg); } catch { /* keep as is */ }

  if (kind === "c") viewCategory(arg);
  else if (kind === "a") viewApp(arg);
  else viewHome();
  if (scroll) window.scrollTo(0, 0);
}

/* ───── header: language, theme, GitHub ───── */

function renderChrome() {
  document.documentElement.lang = lang;
  brand.textContent = t("title");

  langBtn.textContent = lang === "ru" ? "EN" : "RU";
  langBtn.title = t("langTitle");
  langBtn.setAttribute("aria-label", t("langTitle"));

  const next = theme === "dark" ? "light" : "dark";
  themeBtn.replaceChildren(theme === "dark" ? ICONS.sun() : ICONS.moon());
  const themeLabel = next === "light" ? t("toLight") : t("toDark");
  themeBtn.title = themeLabel;
  themeBtn.setAttribute("aria-label", themeLabel);

  if (DATA && DATA.repo_url) ghLink.href = safeUrl(DATA.repo_url);
  if (!ghLink.firstChild) ghLink.append(ICONS.github());
  ghLink.hidden = false;

  footer.replaceChildren(DATA && DATA.updated_at ? `${t("updated")}: ${fmtDate(DATA.updated_at)}` : "");
}

function setTheme(value) {
  theme = value;
  document.documentElement.dataset.theme = theme;
  renderChrome();
}

themeBtn.addEventListener("click", () => {
  setTheme(theme === "dark" ? "light" : "dark");
  store("theme", theme);
});

langBtn.addEventListener("click", () => {
  lang = lang === "ru" ? "en" : "ru";
  store("lang", lang);
  renderChrome();
  render(false);
});

// Follow the system theme until the user picks one manually.
if (window.matchMedia) {
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", (e) => {
    if (!hasStored("theme")) setTheme(e.matches ? "dark" : "light");
  });
}

async function init() {
  renderChrome();
  try {
    const res = await fetch("data/apps.json", { cache: "no-cache" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    DATA = await res.json();
  } catch (err) {
    show(el("p", { class: "note center" }, `${t("loadError")} (${err.message}).`));
    return;
  }
  renderChrome();
  window.addEventListener("hashchange", () => render());
  render();
}

init();
