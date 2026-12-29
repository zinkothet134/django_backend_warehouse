(function () {
    "use strict";
    const field = document.getElementById("chue-access-code");
    const button = document.getElementById("chue-copy-code");
    const status = document.getElementById("chue-copy-status");
    if (!field || !button || !status) return;

    function selectCode() {
        field.focus();
        field.select();
        field.setSelectionRange(0, field.value.length);
    }

    button.addEventListener("click", async function () {
        if (!field.value) return;
        let copied = false;
        try {
            if (navigator.clipboard && navigator.clipboard.writeText) {
                await navigator.clipboard.writeText(field.value);
                copied = true;
            }
        } catch (_) {
            // Permission may be denied, or the local server may use HTTP.
        }
        if (!copied && field.value) {
            selectCode();
            try {
                copied = typeof document.execCommand === "function" &&
                    document.execCommand("copy");
            } catch (_) {
                copied = false;
            }
        }
        if (!field.value) return;
        status.textContent = copied
            ? "Copied successfully / ကူးယူပြီးပါပြီ။"
            : "Code selected. Use Copy or Ctrl/Cmd+C / Code ကို ကိုယ်တိုင်ကူးယူပါ။";
    });

    // Avoid revealing the code again if the browser restores this page from
    // its back/forward cache. No clipboard or browser-storage persistence.
    function clearCode() {
        field.value = "";
        field.defaultValue = "";
        field.removeAttribute("value");
        button.disabled = true;
        status.textContent = "This code is no longer displayed. Generate a new code if needed.";
    }
    window.addEventListener("pagehide", clearCode);
    window.addEventListener("pageshow", function (event) {
        if (event.persisted) clearCode();
    });
})();
