"use strict";
document.addEventListener("submit", function (event) {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.matches("[data-record-action]")) return;
    const action = form.dataset.recordAction;
    if (!window.confirm("Confirm action: " + action + "? Please verify the record before continuing.")) event.preventDefault();
}, true);
