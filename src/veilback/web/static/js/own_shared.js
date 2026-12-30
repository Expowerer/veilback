// A report somebody opened to you: once the access ends, the open page stops showing it.
(function () {
  var url = document.currentScript.dataset.live;
  var check = function () {
    fetch(url, { cache: "no-store", redirect: "manual", credentials: "same-origin" }).then(function (answer) {
      if (answer.status !== 204) {
        document.body.textContent = "";
        location.reload();
      }
    }).catch(function () {});
  };
  setInterval(check, 10000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) check(); });
  window.addEventListener("pageshow", check);
})();
