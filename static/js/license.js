/* Copy buttons on the license status page: <button data-copy-from="element-id" data-copy-done="Copied ✓"> */
(function () {
  document.querySelectorAll("[data-copy-from]").forEach(function (button) {
    var label = button.textContent;
    button.addEventListener("click", async function () {
      var source = document.getElementById(button.getAttribute("data-copy-from"));
      if (!source) return;
      var text = "value" in source ? source.value : source.textContent;
      try {
        if (navigator.clipboard && window.isSecureContext) {
          await navigator.clipboard.writeText(text);
        } else {
          source.focus();
          source.select();
          if (!document.execCommand("copy")) throw new Error("copy unsupported");
        }
        button.textContent = button.getAttribute("data-copy-done") || "Copied";
        setTimeout(function () { button.textContent = label; }, 2000);
      } catch (error) {
        source.focus();
        source.select();   // the person can press Ctrl+C themselves
      }
    });
  });
})();
