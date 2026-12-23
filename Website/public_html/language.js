"use strict";

(() => {
  const url = new URL(window.location.href);
  const explicit = url.searchParams.get("lang");

  // Each clean URL owns its language. Never redirect based on the browser or
  // a saved preference: both language versions must remain directly accessible.
  // Only legacy links with an explicit language choice need normalization.
  if (explicit !== "en" && explicit !== "es") return;

  const alternate = document.querySelector(
    `link[rel="alternate"][hreflang="${explicit}"]`,
  );
  if (!alternate) return;

  const target = new URL(url);
  // Keep local previews on their own origin; hreflang uses the public domain.
  target.pathname = new URL(alternate.getAttribute("href"), url).pathname;
  target.searchParams.delete("lang");
  window.location.replace(target.href);
})();
