"use strict";

(() => {
  const url = new URL(window.location.href);
  const supported = (value) => value === "en" || value === "es";
  const explicit = url.searchParams.get("lang");
  const current = document.documentElement.lang;
  const pageForLanguage = (language) => {
    const alternate = document.querySelector(
      `link[rel="alternate"][hreflang="${language}"]`,
    );
    const path = alternate
      ? new URL(alternate.getAttribute("href"), url).pathname
      : new URL(language === "es" ? "es.html" : "./", url).pathname;
    // SEO links use the public domain; keep previews and redirects on this origin.
    const target = new URL(url);
    target.pathname = path;
    return target;
  };
  let saved;
  try {
    saved = localStorage.getItem("m111-language");
  } catch {
    /* Storage may be blocked. */
  }
  const browser = (navigator.languages || [navigator.language])
    .map((language) => language.toLowerCase().split("-")[0])
    .find(supported);
  // A direct Spanish URL is always Spanish; English pages detect preferences.
  const language = supported(explicit)
    ? explicit
    : current === "es"
      ? "es"
      : supported(saved)
        ? saved
        : browser || "en";
  if (supported(explicit)) {
    try {
      localStorage.setItem("m111-language", explicit);
    } catch {
      /* URL still works. */
    }
  }
  if (language !== current) {
    const target = pageForLanguage(language);
    target.search = url.search;
    target.hash = url.hash;
    window.location.replace(target.href);
    return;
  }
  // The HTML links to the clean, canonical URLs that crawlers should see. The
  // explicit ?lang= choice is added only when someone is about to follow the
  // link, so it still beats the browser language when storage is blocked.
  const prepare = (link) => {
    const target = pageForLanguage(link.dataset.language);
    target.search = window.location.search;
    target.searchParams.set("lang", link.dataset.language);
    target.hash = window.location.hash;
    link.href = target.href;
  };
  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("[data-language]").forEach((link) => {
      // pointerdown covers middle clicks and context menus; focus covers keys.
      link.addEventListener("pointerdown", () => prepare(link));
      link.addEventListener("focus", () => prepare(link));
      link.addEventListener("click", () => {
        prepare(link);
        try {
          localStorage.setItem("m111-language", link.dataset.language);
        } catch {
          /* Optional. */
        }
      });
    });
  });
})();
