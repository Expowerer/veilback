// Narrows a long list of checkboxes to what is typed. The list works without it; ticks stay while the filter changes.
"use strict";
document.querySelectorAll("[data-pick-filter]").forEach(function (input) {
  var form = input.closest("form");
  input.hidden = false;
  input.addEventListener("input", function () {
    var needle = input.value.trim().toLocaleLowerCase();
    form.querySelectorAll("label.pick").forEach(function (label) {
      var ticked = label.querySelector("input").checked;
      label.hidden = !ticked && label.textContent.toLocaleLowerCase().indexOf(needle) < 0;
    });
  });
  input.addEventListener("keydown", function (event) {
    if (event.key === "Enter") event.preventDefault(); // Enter in the search box sends nothing
  });
});
