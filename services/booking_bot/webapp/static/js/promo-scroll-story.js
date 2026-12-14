/* Mobile-first choreography; the vendored Scroll Craft engine stays unchanged. */
(() => {
    'use strict';
    const root = document.querySelector('body.promo-premium main');
    if (!root || !window.ScrollCraft || !window.matchMedia) return;
    const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
    const act = root.querySelector('[data-story-voice-act]');
    const stage = root.querySelector('[data-story-stage]');
    const board = stage?.querySelector('.story-voice-board');
    if (!act || !stage || !board) return;
    let instance = null, mode = '', resizeFrame = 0, scrollFrame = 0;
    const dock = document.querySelector('.dock');

    function clear() {
        if (instance) { instance.destroy(); instance = null; }
        act.setAttribute('data-sc-act','flow');
        act.removeAttribute('data-sc-span');
        act.removeAttribute('data-story-animated');
        act.removeAttribute('data-story-phase');
        act.removeAttribute('data-story-mode');
        act.removeAttribute('data-sc-verify-state');
        act.classList.remove('sc-act--pinned');
        act.style.removeProperty('height');
        act.style.removeProperty('--sc-p');
        act.style.removeProperty('--story-span');
        act.style.removeProperty('--story-dock');
        stage.removeAttribute('data-sc-stage');
        stage.classList.remove('sc-stage');
        root.querySelectorAll('[data-sc-parallax]').forEach(el => el.style.removeProperty('transform'));
        root.querySelectorAll('[data-story-reveal]').forEach(el => {
            el.removeAttribute('data-sc-reveal');
            el.removeAttribute('data-sc-reveal-at');
            el.style.removeProperty('clip-path');
        });
        mode = '';
    }

    function measure() {
        const mobile = innerWidth <= 900;
        const dockHeight = dock && getComputedStyle(dock).display !== 'none'
            ? Math.ceil(dock.getBoundingClientRect().height) : 0;
        act.style.setProperty('--story-dock', dockHeight + 'px');
        // Pin only when the entire scene fits above the actual fixed dock.
        // On very short/zoomed screens keep the same progression in normal flow.
        const available = Math.min(innerHeight, window.visualViewport?.height || innerHeight) - dockHeight - 24;
        const fits = board.getBoundingClientRect().height <= available;
        return { mode: fits ? (mobile ? 'mobile-pin' : 'desktop-pin') : 'flow', mobile, dockHeight };
    }

    function updatePhase() {
        if (!instance) return;
        const p = Number(act.style.getPropertyValue('--sc-p')) || 0;
        const phase = p < .30 ? 'say' : p < .68 ? 'parse' : 'book';
        act.setAttribute('data-story-phase', phase);
        act.setAttribute('data-sc-verify-state', phase + ':' + Math.round(p * 100));
    }

    function setup() {
        if (motion.matches) { clear(); return; }
        // Mobile keyboards resize the visual viewport without changing the
        // intended scene layout. Never collapse earlier pinned space mid-input.
        const editing = document.activeElement?.matches(
            'input:not([type="checkbox"]):not([type="radio"]), textarea, select, [contenteditable="true"]'
        );
        if (instance && (editing || document.body.classList.contains('modal-open'))) return;
        const measured = measure();
        if (instance && measured.mode === mode) {
            // The upstream resize handler skips height-only changes on phones.
            // Recompute act geometry when the browser toolbar or viewport moves.
            instance.layout();
            updatePhase();
            return;
        }
        clear();
        act.style.setProperty('--story-dock', measured.dockHeight + 'px');
        mode = measured.mode;
        act.setAttribute('data-story-mode', mode);
        act.setAttribute('data-story-animated','');
        if (mode !== 'flow') {
            const span = measured.mobile ? '1.85' : '1.65';
            act.setAttribute('data-sc-act','pin');
            act.setAttribute('data-sc-span', span);
            act.style.setProperty('--story-span', span);
            stage.setAttribute('data-sc-stage','');
        }
        root.querySelectorAll('[data-story-reveal]').forEach(el => {
            el.setAttribute('data-sc-reveal','left');
            el.setAttribute('data-sc-reveal-at','0.12 0.42');
        });
        try {
            instance = window.ScrollCraft.mount(root);
            updatePhase();
        } catch (error) {
            clear();
            console.warn('ServGo motion fallback',error);
        }
    }

    function scheduleLayout() {
        if (resizeFrame) return;
        resizeFrame = requestAnimationFrame(() => { resizeFrame = 0; setup(); });
    }
    function schedulePhase() {
        if (!instance || scrollFrame) return;
        // Run after the engine's own scroll read.
        scrollFrame = requestAnimationFrame(() => {
            scrollFrame = requestAnimationFrame(() => { scrollFrame = 0; updatePhase(); });
        });
    }
    if (motion.addEventListener) motion.addEventListener('change',scheduleLayout);
    else if (motion.addListener) motion.addListener(scheduleLayout);
    window.addEventListener('resize',scheduleLayout,{passive:true});
    window.visualViewport?.addEventListener('resize',scheduleLayout,{passive:true});
    window.addEventListener('scroll',schedulePhase,{passive:true});
    document.addEventListener('focusout',scheduleLayout);
    if (window.ResizeObserver) {
        const observer = new ResizeObserver(scheduleLayout);
        observer.observe(board);
        if (dock) observer.observe(dock);
    }
    document.fonts?.ready.then(scheduleLayout);
    setup();
})();
