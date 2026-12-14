/* Brand choreography. Vendor engine is untouched. */
(() => {
    'use strict';
    const root = document.querySelector('body.promo-premium main');
    if (!root || !window.ScrollCraft || !window.matchMedia) return;
    const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
    const roomy = window.matchMedia('(min-width: 1000px) and (min-height: 780px)');
    const act = root.querySelector('[data-story-voice-act]');
    const stage = root.querySelector('[data-story-stage]');
    if (!act || !stage) return;
    let instance = null;
    function cleanup() {
        if (instance) { instance.destroy(); instance = null; }
        act.setAttribute('data-sc-act','flow');
        act.removeAttribute('data-sc-span');
        act.removeAttribute('data-story-animated');
        act.classList.remove('sc-act--pinned');
        act.style.removeProperty('height');
        act.style.removeProperty('--sc-p');
        stage.removeAttribute('data-sc-stage');
        stage.classList.remove('sc-stage');
        root.querySelectorAll('[data-sc-parallax]').forEach(el => el.style.removeProperty('transform'));
        root.querySelectorAll('[data-story-reveal]').forEach(el => {
            el.removeAttribute('data-sc-reveal');
            el.removeAttribute('data-sc-reveal-at');
            el.style.removeProperty('clip-path');
        });
    }
    function setup() {
        cleanup();
        // Keep mobile, reduced-motion and failure modes fully in normal flow.
        if (motion.matches || !roomy.matches) return;
        act.setAttribute('data-sc-act','pin');
        act.setAttribute('data-sc-span','1.65');
        act.setAttribute('data-story-animated','');
        stage.setAttribute('data-sc-stage','');
        root.querySelectorAll('[data-story-reveal]').forEach(el => {
            el.setAttribute('data-sc-reveal','left');
            el.setAttribute('data-sc-reveal-at','0.12 0.42');
        });
        try { instance = window.ScrollCraft.mount(root); }
        catch (error) { cleanup(); console.warn('ServGo motion fallback',error); }
    }
    const subscribe = media => {
        if (media.addEventListener) media.addEventListener('change',setup);
        else if (media.addListener) media.addListener(setup);
    };
    subscribe(motion); subscribe(roomy);
    setup();
})();
