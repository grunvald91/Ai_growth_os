/* Explicit presentation CTA: reopen the existing form, never submit it. */
(() => {
    if (!document.body.hasAttribute("data-promo-open-connect")) return;
    const button = document.querySelector("#launch [data-open-connect-form]");
    if (button) button.click();
})();
