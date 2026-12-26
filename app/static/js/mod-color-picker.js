/**
 * Portal-wide Color Picker (Hue Ring + Saturation & Lightness Bars + HEX/RGB)
 * Automatically enhances all <input type="color"> elements across the portal
 * for consistent touch & desktop UX in Light, Dark, and OLED modes.
 */
(function (global) {
    'use strict';

    const DEFAULT_COLOR = '#3b82f6';
    const ENHANCED_ATTR = 'data-mod-color-enhanced';

    function getI18n() {
        const defaults = {
            title: 'Farbe wählen',
            choose: 'Farbe wählen',
            reset: 'Zurücksetzen',
            apply: 'Übernehmen',
            close: 'Schließen',
        };
        try {
            const raw = document.body && document.body.getAttribute('data-color-picker-i18n');
            if (raw) {
                const parsed = JSON.parse(raw);
                if (parsed && typeof parsed === 'object') {
                    return Object.assign(defaults, parsed);
                }
            }
        } catch (e) {}
        return defaults;
    }

    function clamp(val, min, max) {
        return Math.min(max, Math.max(min, val));
    }

    function normalizeHex(val) {
        if (!val) return null;
        let s = String(val).trim();
        if (!s.startsWith('#')) s = '#' + s;
        if (/^#[0-9a-fA-F]{3}$/.test(s)) {
            s = '#' + s[1] + s[1] + s[2] + s[2] + s[3] + s[3];
        }
        if (/^#[0-9a-fA-F]{6}$/.test(s)) {
            return s.toLowerCase();
        }
        return null;
    }

    function hexToRgb(hex) {
        const norm = normalizeHex(hex) || DEFAULT_COLOR;
        return {
            r: parseInt(norm.slice(1, 3), 16),
            g: parseInt(norm.slice(3, 5), 16),
            b: parseInt(norm.slice(5, 7), 16),
        };
    }

    function rgbToHex(r, g, b) {
        const toHex = (n) => clamp(Math.round(n), 0, 255).toString(16).padStart(2, '0');
        return '#' + toHex(r) + toHex(g) + toHex(b);
    }

    function rgbToHsl(r, g, b) {
        r /= 255;
        g /= 255;
        b /= 255;
        const max = Math.max(r, g, b);
        const min = Math.min(r, g, b);
        let h = 0;
        let s = 0;
        const l = (max + min) / 2;

        if (max !== min) {
            const d = max - min;
            s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
            switch (max) {
                case r: h = (g - b) / d + (g < b ? 6 : 0); break;
                case g: h = (b - r) / d + 2; break;
                case b: h = (r - g) / d + 4; break;
            }
            h *= 60;
        }
        return { h: Math.round(h), s: Math.round(s * 100), l: Math.round(l * 100) };
    }

    function hslToRgb(h, s, l) {
        h = ((h % 360) + 360) % 360;
        s = clamp(s, 0, 100) / 100;
        l = clamp(l, 0, 100) / 100;
        const c = (1 - Math.abs(2 * l - 1)) * s;
        const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
        const m = l - c / 2;
        let r = 0, g = 0, b = 0;
        if (h < 60) { r = c; g = x; b = 0; }
        else if (h < 120) { r = x; g = c; b = 0; }
        else if (h < 180) { r = 0; g = c; b = x; }
        else if (h < 240) { r = 0; g = x; b = c; }
        else if (h < 300) { r = x; g = 0; b = c; }
        else { r = c; g = 0; b = x; }
        return {
            r: Math.round((r + m) * 255),
            g: Math.round((g + m) * 255),
            b: Math.round((b + m) * 255),
        };
    }

    function hslToHex(h, s, l) {
        const rgb = hslToRgb(h, s, l);
        return rgbToHex(rgb.r, rgb.g, rgb.b);
    }

    // Shared singleton popover/dialog state
    let backdropEl = null;
    let panelEl = null;
    let activeInput = null;
    let activeTrigger = null;
    let initialHex = DEFAULT_COLOR;
    let state = { h: 217, s: 91, l: 60 };
    let els = {};

    function ensureOverlay() {
        if (panelEl) return;
        const i18n = getI18n();

        backdropEl = document.createElement('div');
        backdropEl.className = 'mod-color-backdrop';
        backdropEl.hidden = true;

        panelEl = document.createElement('div');
        panelEl.className = 'mod-color-popover';
        panelEl.setAttribute('role', 'dialog');
        panelEl.setAttribute('aria-modal', 'true');
        panelEl.setAttribute('aria-label', i18n.title);
        panelEl.hidden = true;

        panelEl.innerHTML = `
            <div class="mod-color-popover__head">
                <span class="mod-color-popover__title">${i18n.title}</span>
                <button type="button" class="btn-close mod-color-popover__close" aria-label="${i18n.close}"></button>
            </div>
            <div class="mod-color-stage">
                <div class="mod-color-bar mod-color-bar--sat" role="slider" aria-label="Saturation" aria-valuemin="0" aria-valuemax="100" tabindex="0">
                    <div class="mod-color-bar__track"></div>
                    <div class="mod-color-bar__thumb"></div>
                </div>
                <div class="mod-color-wheel" role="slider" aria-label="Hue" aria-valuemin="0" aria-valuemax="360" tabindex="0">
                    <div class="mod-color-wheel__ring"></div>
                    <div class="mod-color-wheel__inner"></div>
                    <div class="mod-color-wheel__thumb"></div>
                </div>
                <div class="mod-color-bar mod-color-bar--light" role="slider" aria-label="Lightness" aria-valuemin="0" aria-valuemax="100" tabindex="0">
                    <div class="mod-color-bar__track"></div>
                    <div class="mod-color-bar__thumb"></div>
                </div>
            </div>
            <div class="mod-color-preview-wrap">
                <span class="mod-color-preview"></span>
            </div>
            <div class="mod-color-fields">
                <div class="mod-color-field mod-color-field--hex">
                    <span class="mod-color-field__label">#</span>
                    <input type="text" class="mod-color-field__input mod-color-hex-input" maxlength="6" spellcheck="false" autocomplete="off" aria-label="HEX">
                </div>
                <div class="mod-color-field-row">
                    <span class="mod-color-field__label mod-color-field__label--rgb">RGB</span>
                    <input type="number" class="mod-color-field__input mod-color-rgb-r" min="0" max="255" aria-label="R">
                    <input type="number" class="mod-color-field__input mod-color-rgb-g" min="0" max="255" aria-label="G">
                    <input type="number" class="mod-color-field__input mod-color-rgb-b" min="0" max="255" aria-label="B">
                </div>
            </div>
            <div class="mod-color-popover__foot">
                <button type="button" class="btn mod-pill-btn mod-pill-btn--outline-muted mod-color-reset-btn">${i18n.reset}</button>
                <button type="button" class="btn mod-pill-btn mod-pill-btn--accent mod-color-apply-btn">${i18n.apply}</button>
            </div>
        `;

        document.body.appendChild(backdropEl);
        document.body.appendChild(panelEl);

        els = {
            closeBtn: panelEl.querySelector('.mod-color-popover__close'),
            satBar: panelEl.querySelector('.mod-color-bar--sat'),
            satTrack: panelEl.querySelector('.mod-color-bar--sat .mod-color-bar__track'),
            satThumb: panelEl.querySelector('.mod-color-bar--sat .mod-color-bar__thumb'),
            wheel: panelEl.querySelector('.mod-color-wheel'),
            wheelThumb: panelEl.querySelector('.mod-color-wheel__thumb'),
            lightBar: panelEl.querySelector('.mod-color-bar--light'),
            lightTrack: panelEl.querySelector('.mod-color-bar--light .mod-color-bar__track'),
            lightThumb: panelEl.querySelector('.mod-color-bar--light .mod-color-bar__thumb'),
            preview: panelEl.querySelector('.mod-color-preview'),
            hexInput: panelEl.querySelector('.mod-color-hex-input'),
            rInput: panelEl.querySelector('.mod-color-rgb-r'),
            gInput: panelEl.querySelector('.mod-color-rgb-g'),
            bInput: panelEl.querySelector('.mod-color-rgb-b'),
            resetBtn: panelEl.querySelector('.mod-color-reset-btn'),
            applyBtn: panelEl.querySelector('.mod-color-apply-btn'),
        };

        bindPointerTrack(els.satBar, (ratio) => {
            state.s = Math.round((1 - ratio) * 100);
            commitFromHsl(true);
        });

        bindPointerTrack(els.lightBar, (ratio) => {
            state.l = Math.round((1 - ratio) * 100);
            commitFromHsl(true);
        });

        bindWheelPointer(els.wheel);

        els.hexInput.addEventListener('input', () => {
            const norm = normalizeHex(els.hexInput.value);
            if (norm) {
                const rgb = hexToRgb(norm);
                state = rgbToHsl(rgb.r, rgb.g, rgb.b);
                renderUI({ skipHex: true });
                pushToInput(norm, true);
            }
        });

        const onRgbInput = () => {
            const r = clamp(parseInt(els.rInput.value || '0', 10) || 0, 0, 255);
            const g = clamp(parseInt(els.gInput.value || '0', 10) || 0, 0, 255);
            const b = clamp(parseInt(els.bInput.value || '0', 10) || 0, 0, 255);
            const hex = rgbToHex(r, g, b);
            state = rgbToHsl(r, g, b);
            renderUI({ skipRgb: true });
            pushToInput(hex, true);
        };
        [els.rInput, els.gInput, els.bInput].forEach(inp => inp.addEventListener('input', onRgbInput));

        els.resetBtn.addEventListener('click', () => {
            setFromHex(initialHex, true);
        });

        els.applyBtn.addEventListener('click', () => closePicker(true));
        els.closeBtn.addEventListener('click', () => closePicker(true));
        backdropEl.addEventListener('click', () => closePicker(true));

        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && panelEl && !panelEl.hidden) {
                e.preventDefault();
                closePicker(true);
            }
        });

        window.addEventListener('resize', () => {
            if (panelEl && !panelEl.hidden) positionPanel();
        }, { passive: true });
    }

    function bindPointerTrack(trackEl, onRatio) {
        function update(clientY) {
            const rect = trackEl.getBoundingClientRect();
            if (!rect.height) return;
            const ratio = clamp((clientY - rect.top) / rect.height, 0, 1);
            onRatio(ratio);
        }
        trackEl.addEventListener('pointerdown', (e) => {
            e.preventDefault();
            trackEl.setPointerCapture(e.pointerId);
            update(e.clientY);
        });
        trackEl.addEventListener('pointermove', (e) => {
            if (e.buttons === 0 && e.pointerType === 'mouse') return;
            if (!trackEl.hasPointerCapture(e.pointerId)) return;
            update(e.clientY);
        });
        trackEl.addEventListener('keydown', (e) => {
            const isSat = trackEl.classList.contains('mod-color-bar--sat');
            const step = e.shiftKey ? 10 : 2;
            if (e.key === 'ArrowUp' || e.key === 'ArrowRight') {
                e.preventDefault();
                if (isSat) state.s = clamp(state.s + step, 0, 100);
                else state.l = clamp(state.l + step, 0, 100);
                commitFromHsl(true);
            } else if (e.key === 'ArrowDown' || e.key === 'ArrowLeft') {
                e.preventDefault();
                if (isSat) state.s = clamp(state.s - step, 0, 100);
                else state.l = clamp(state.l - step, 0, 100);
                commitFromHsl(true);
            }
        });
    }

    function bindWheelPointer(wheelEl) {
        function update(clientX, clientY) {
            const rect = wheelEl.getBoundingClientRect();
            const cx = rect.left + rect.width / 2;
            const cy = rect.top + rect.height / 2;
            const dx = clientX - cx;
            const dy = clientY - cy;
            // 0deg at top (12 o'clock), clockwise matching conic-gradient(from 0deg, ...)
            let deg = (Math.atan2(dx, -dy) * 180) / Math.PI;
            if (deg < 0) deg += 360;
            state.h = Math.round(deg) % 360;
            commitFromHsl(true);
        }
        wheelEl.addEventListener('pointerdown', (e) => {
            e.preventDefault();
            wheelEl.setPointerCapture(e.pointerId);
            update(e.clientX, e.clientY);
        });
        wheelEl.addEventListener('pointermove', (e) => {
            if (e.buttons === 0 && e.pointerType === 'mouse') return;
            if (!wheelEl.hasPointerCapture(e.pointerId)) return;
            update(e.clientX, e.clientY);
        });
        wheelEl.addEventListener('keydown', (e) => {
            const step = e.shiftKey ? 15 : 3;
            if (e.key === 'ArrowRight' || e.key === 'ArrowUp') {
                e.preventDefault();
                state.h = (state.h + step) % 360;
                commitFromHsl(true);
            } else if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') {
                e.preventDefault();
                state.h = (state.h - step + 360) % 360;
                commitFromHsl(true);
            }
        });
    }

    function renderUI(opts = {}) {
        const hex = hslToHex(state.h, state.s, state.l);
        const rgb = hslToRgb(state.h, state.s, state.l);
        const pureHue = `hsl(${state.h}, 100%, 50%)`;
        const greyAtL = `hsl(${state.h}, 0%, ${state.l}%)`;
        const fullSatAtL = `hsl(${state.h}, 100%, ${state.l}%)`;
        const hueAtSat = `hsl(${state.h}, ${state.s}%, 50%)`;

        // Saturation bar gradient (top = 100%, bottom = 0%)
        els.satTrack.style.background = `linear-gradient(to bottom, ${fullSatAtL}, ${greyAtL})`;
        els.satThumb.style.top = `${100 - state.s}%`;
        els.satThumb.style.backgroundColor = hex;
        els.satBar.setAttribute('aria-valuenow', String(state.s));

        // Lightness bar gradient (top = 100% white, middle = 50% hueAtSat, bottom = 0% black)
        els.lightTrack.style.background = `linear-gradient(to bottom, #ffffff, ${hueAtSat}, #000000)`;
        els.lightThumb.style.top = `${100 - state.l}%`;
        els.lightThumb.style.backgroundColor = hex;
        els.lightBar.setAttribute('aria-valuenow', String(state.l));

        // Wheel thumb position on ring midpoint (radius ~ 40% of wheel box)
        const rad = ((state.h - 90) * Math.PI) / 180;
        const ringRadiusPct = 40;
        const tx = 50 + ringRadiusPct * Math.cos(rad);
        const ty = 50 + ringRadiusPct * Math.sin(rad);
        els.wheelThumb.style.left = `${tx}%`;
        els.wheelThumb.style.top = `${ty}%`;
        els.wheelThumb.style.backgroundColor = pureHue;
        els.wheel.setAttribute('aria-valuenow', String(state.h));

        els.preview.style.backgroundColor = hex;
        if (!opts.skipHex) {
            els.hexInput.value = hex.slice(1).toUpperCase();
        }
        if (!opts.skipRgb) {
            els.rInput.value = String(rgb.r);
            els.gInput.value = String(rgb.g);
            els.bInput.value = String(rgb.b);
        }
    }

    function pushToInput(hex, emitInput) {
        if (!activeInput) return;
        const norm = normalizeHex(hex) || DEFAULT_COLOR;
        if (activeInput._modColorSetRaw) {
            activeInput._modColorSetRaw(norm);
        } else {
            activeInput.value = norm;
        }
        if (activeTrigger) {
            activeTrigger.style.setProperty('--mod-color-value', norm);
        }
        if (emitInput) {
            activeInput.dispatchEvent(new Event('input', { bubbles: true }));
        }
    }

    function commitFromHsl(emitInput) {
        const hex = hslToHex(state.h, state.s, state.l);
        renderUI();
        pushToInput(hex, emitInput);
    }

    function setFromHex(hex, emitInput) {
        const norm = normalizeHex(hex) || DEFAULT_COLOR;
        const rgb = hexToRgb(norm);
        state = rgbToHsl(rgb.r, rgb.g, rgb.b);
        renderUI();
        pushToInput(norm, emitInput);
    }

    function positionPanel() {
        if (!panelEl || !activeTrigger) return;
        const isMobile = window.matchMedia('(max-width: 575.98px)').matches;
        if (isMobile) {
            panelEl.style.left = '';
            panelEl.style.top = '';
            panelEl.classList.add('mod-color-popover--sheet');
            return;
        }
        panelEl.classList.remove('mod-color-popover--sheet');
        const rect = activeTrigger.getBoundingClientRect();
        const pw = panelEl.offsetWidth || 292;
        const ph = panelEl.offsetHeight || 390;
        const pad = 12;

        let left = rect.left;
        if (left + pw > window.innerWidth - pad) {
            left = Math.max(pad, window.innerWidth - pw - pad);
        }
        let top = rect.bottom + 8;
        if (top + ph > window.innerHeight - pad) {
            const above = rect.top - ph - 8;
            top = above >= pad ? above : Math.max(pad, window.innerHeight - ph - pad);
        }
        panelEl.style.left = `${Math.round(left)}px`;
        panelEl.style.top = `${Math.round(top)}px`;
    }

    function openPicker(input, trigger) {
        ensureOverlay();
        if (activeInput === input && !panelEl.hidden) {
            closePicker(true);
            return;
        }
        activeInput = input;
        activeTrigger = trigger;
        initialHex = normalizeHex(input.value) || DEFAULT_COLOR;
        setFromHex(initialHex, false);

        backdropEl.hidden = false;
        panelEl.hidden = false;
        positionPanel();
        requestAnimationFrame(() => {
            if (panelEl) panelEl.classList.add('is-open');
            if (backdropEl) backdropEl.classList.add('is-open');
        });
    }

    function closePicker(emitChange) {
        if (!panelEl || panelEl.hidden) return;
        const closedInput = activeInput;
        panelEl.classList.remove('is-open');
        backdropEl.classList.remove('is-open');
        panelEl.hidden = true;
        backdropEl.hidden = true;
        if (emitChange && closedInput) {
            closedInput.dispatchEvent(new Event('change', { bubbles: true }));
        }
        activeInput = null;
        activeTrigger = null;
    }

    function enhanceInput(input) {
        if (!input || input.getAttribute(ENHANCED_ATTR) === '1') return;
        if (input.type !== 'color') return;
        input.setAttribute(ENHANCED_ATTR, '1');

        const initial = normalizeHex(input.value) || DEFAULT_COLOR;
        const trigger = document.createElement('button');
        trigger.type = 'button';
        trigger.className = 'mod-color-trigger';
        if (input.classList.contains('w-100')) {
            trigger.classList.add('mod-color-trigger--block');
        }
        if (input.classList.contains('form-control-sm')) {
            trigger.classList.add('mod-color-trigger--sm');
        }
        trigger.title = input.title || getI18n().choose;
        trigger.setAttribute('aria-label', input.getAttribute('aria-label') || input.title || getI18n().choose);
        trigger.style.setProperty('--mod-color-value', initial);
        trigger.innerHTML = '<span class="mod-color-trigger__swatch"></span>';

        input.classList.add('mod-color-native-input');
        input.tabIndex = -1;
        input.setAttribute('aria-hidden', 'true');
        input.insertAdjacentElement('afterend', trigger);

        // Hook value setter so programmatic input.value = '#...' updates swatch immediately
        const protoDesc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
        if (protoDesc && protoDesc.get && protoDesc.set) {
            input._modColorSetRaw = (v) => protoDesc.set.call(input, v);
            Object.defineProperty(input, 'value', {
                configurable: true,
                enumerable: true,
                get() {
                    return protoDesc.get.call(input);
                },
                set(v) {
                    protoDesc.set.call(input, v);
                    const norm = normalizeHex(v) || DEFAULT_COLOR;
                    trigger.style.setProperty('--mod-color-value', norm);
                },
            });
        }

        const syncFromInput = () => {
            const norm = normalizeHex(input.value) || DEFAULT_COLOR;
            trigger.style.setProperty('--mod-color-value', norm);
        };
        input.addEventListener('input', syncFromInput);
        input.addEventListener('change', syncFromInput);

        // Clicking associated <label for="..."> opens our picker instead of native browser picker
        if (input.id) {
            document.querySelectorAll(`label[for="${CSS.escape(input.id)}"]`).forEach((lbl) => {
                lbl.addEventListener('click', (e) => {
                    e.preventDefault();
                    openPicker(input, trigger);
                });
            });
        }

        trigger.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            if (input.disabled) return;
            openPicker(input, trigger);
        });
    }

    function initAll(root) {
        const scope = root && root.querySelectorAll ? root : document;
        scope.querySelectorAll('input[type="color"]').forEach(enhanceInput);
    }

    function observeDom() {
        if (typeof MutationObserver === 'undefined' || !document.body) return;
        const obs = new MutationObserver((mutations) => {
            for (const m of mutations) {
                for (const node of m.addedNodes) {
                    if (node.nodeType !== 1) continue;
                    if (node.matches && node.matches('input[type="color"]')) {
                        enhanceInput(node);
                    } else if (node.querySelectorAll) {
                        node.querySelectorAll('input[type="color"]').forEach(enhanceInput);
                    }
                }
            }
        });
        obs.observe(document.body, { childList: true, subtree: true });
    }

    document.addEventListener('DOMContentLoaded', () => {
        initAll(document);
        observeDom();
    });

    global.ModColorPicker = {
        enhance: enhanceInput,
        initAll: initAll,
        open: openPicker,
        close: () => closePicker(true),
    };
})(window);
