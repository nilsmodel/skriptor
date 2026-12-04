// Browser-level navigation the router cannot do (full page loads, downloads).
// A module of its own so tests can replace it.

// Leave the SPA for another URL (identity provider, a fresh page load).
export function goTo(url: string): void {
  window.location.assign(url);
}

// Start a download from a same-origin URL that answers with
// Content-Disposition: attachment (the page stays where it is).
export function startDownload(url: string): void {
  const a = document.createElement("a");
  a.href = url;
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
}
