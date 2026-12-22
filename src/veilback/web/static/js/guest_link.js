// The outside reviewer's link is `/app/guest/i#<token>`: a browser sends the fragment to no server and no proxy. This
// takes the token out of the address bar and posts it in the request body. No inline script (W5), no library.

const EN = typeof document !== "undefined" && document.documentElement?.lang === "en";

export const tokenFrom = (hash) => (/^#[A-Za-z0-9_-]{20,100}$/.test(hash) ? hash.slice(1) : "");

function open(form) {
  const token = tokenFrom(window.location.hash);
  const note = document.getElementById("guest-note");
  if (!token) {
    note.textContent = EN ? "Open the link from the mail again." : "Відкрийте посилання з листа ще раз.";
    return;
  }
  window.history.replaceState(null, "", window.location.pathname);
  form.elements.token.value = token;
  form.submit();
}

if (typeof document !== "undefined") {
  const form = document.getElementById("guest-open");
  if (form) {
    open(form);
    window.addEventListener("hashchange", () => open(form)); // another link opened in the same tab
  }
}
