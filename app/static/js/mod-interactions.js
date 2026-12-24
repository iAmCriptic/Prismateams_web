/**
 * Prismateams Shared Micro-Interactions (01–11)
 * Zero design changes — enhances feel, tactile feedback, and transitions.
 */
(function (window, document) {
    'use strict';

    const REDUCED_MOTION = () =>
        window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    let lastPointerX = window.innerWidth / 2;
    let lastPointerY = window.innerHeight / 2;

    document.addEventListener('pointerdown', function (e) {
        if (typeof e.clientX === 'number' && typeof e.clientY === 'number') {
            lastPointerX = e.clientX;
            lastPointerY = e.clientY;
        }
    }, { passive: true, capture: true });

    /* ----------------------------------------------------------------------
       01. Animated Theme Switching
       ---------------------------------------------------------------------- */
    function animateThemeSwitch(applyFn, originEl) {
        if (typeof applyFn !== 'function') return;
        if (REDUCED_MOTION()) {
            applyFn();
            return;
        }

        let x = lastPointerX;
        let y = lastPointerY;
        if (originEl && typeof originEl.getBoundingClientRect === 'function') {
            const r = originEl.getBoundingClientRect();
            x = r.left + r.width / 2;
            y = r.top + r.height / 2;
        }

        const root = document.documentElement;
        root.style.setProperty('--pt-theme-x', Math.round(x) + 'px');
        root.style.setProperty('--pt-theme-y', Math.round(y) + 'px');

        if (typeof document.startViewTransition === 'function') {
            try {
                document.startViewTransition(applyFn);
                return;
            } catch (_) {
                // Fallback below
            }
        }

        root.classList.add('pt-theme-transitioning');
        applyFn();
        window.setTimeout(function () {
            root.classList.remove('pt-theme-transitioning');
        }, 320);
    }

    /* ----------------------------------------------------------------------
       03. Skeleton-to-Content Transition
       ---------------------------------------------------------------------- */
    function revealContent(skeletonEl, contentEl) {
        if (skeletonEl) {
            skeletonEl.hidden = true;
            skeletonEl.style.display = 'none';
        }
        if (contentEl) {
            contentEl.hidden = false;
            if (contentEl.style.display === 'none') {
                contentEl.style.display = '';
            }
            contentEl.classList.remove('is-revealing');
            void contentEl.offsetWidth;
            contentEl.classList.add('is-revealing');
        }
    }

    /* ----------------------------------------------------------------------
       04. Real-Time Input Feedback (Char counters + shake helper)
       ---------------------------------------------------------------------- */
    function initInputFeedback(rootEl) {
        const scope = rootEl || document;
        scope.querySelectorAll('[data-show-counter]').forEach(function (input) {
            if (input.dataset.ptCounterInit === '1') return;
            input.dataset.ptCounterInit = '1';

            const max = parseInt(input.getAttribute('data-char-limit') || input.getAttribute('maxlength') || '0', 10);
            if (!max) return;

            let counter = null;
            const targetSel = input.getAttribute('data-counter-target');
            if (targetSel) {
                counter = document.querySelector(targetSel);
            }
            if (!counter) {
                counter = document.createElement('span');
                counter.className = 'pt-char-counter ms-2';
                const parent = input.parentElement;
                if (parent) parent.appendChild(counter);
            }

            const update = function () {
                const len = (input.value || '').length;
                counter.textContent = len + ' / ' + max;
                const ratio = len / max;
                counter.classList.toggle('is-limit', len >= max);
                counter.classList.toggle('is-warn', ratio >= 0.85 && len < max);
            };

            input.addEventListener('input', update, { passive: true });
            update();
        });
    }

    function shakeInput(el) {
        if (!el || REDUCED_MOTION()) return;
        el.classList.remove('pt-input-shake');
        void el.offsetWidth;
        el.classList.add('pt-input-shake');
        window.setTimeout(function () {
            el.classList.remove('pt-input-shake');
        }, 360);
    }

    /* ----------------------------------------------------------------------
       05. Elastic Overscroll (Touch rubber-band on scroll boundaries)
       ---------------------------------------------------------------------- */
    function initElasticOverscroll() {
        if (REDUCED_MOTION() || !('ontouchstart' in window)) return;
        const selectors = '[data-elastic-scroll], .mod-shell--nav .mod-main';
        document.querySelectorAll(selectors).forEach(function (container) {
            if (container.dataset.ptElasticInit === '1') return;
            container.dataset.ptElasticInit = '1';
            container.classList.add('pt-elastic-target');

            let startY = 0;
            let pulling = false;

            container.addEventListener('touchstart', function (e) {
                if (e.touches.length !== 1) return;
                startY = e.touches[0].clientY;
                pulling = false;
                container.classList.remove('is-snapping');
            }, { passive: true });

            container.addEventListener('touchmove', function (e) {
                if (e.touches.length !== 1) return;
                const dy = e.touches[0].clientY - startY;
                const atTop = container.scrollTop <= 0 && dy > 0;
                const atBottom =
                    container.scrollTop + container.clientHeight >= container.scrollHeight - 1 && dy < 0;

                if (atTop || atBottom) {
                    pulling = true;
                    const damped = (dy * 0.28) / (1 + Math.abs(dy) / 140);
                    const clamped = Math.max(-34, Math.min(34, damped));
                    container.style.setProperty('--pt-overscroll-y', clamped.toFixed(1) + 'px');
                }
            }, { passive: true });

            const snapBack = function () {
                if (!pulling) return;
                pulling = false;
                container.classList.add('is-snapping');
                container.style.setProperty('--pt-overscroll-y', '0px');
            };

            container.addEventListener('touchend', snapBack, { passive: true });
            container.addEventListener('touchcancel', snapBack, { passive: true });
        });
    }

    /* ----------------------------------------------------------------------
       06. Swipe-to-Action (Touch horizontal swipe on opted-in rows)
       ---------------------------------------------------------------------- */
    function initSwipeActions(rootEl) {
        if (!('ontouchstart' in window)) return;
        const scope = rootEl || document;
        const THRESHOLD = 72;

        scope.querySelectorAll('[data-swipe-actions]').forEach(function (row) {
            if (row.dataset.ptSwipeInit === '1') return;
            row.dataset.ptSwipeInit = '1';

            let startX = 0;
            let startY = 0;
            let locked = null; // 'x' | 'y' | null
            let currentDx = 0;

            row.addEventListener('touchstart', function (e) {
                if (e.touches.length !== 1) return;
                startX = e.touches[0].clientX;
                startY = e.touches[0].clientY;
                locked = null;
                currentDx = 0;
                row.style.transition = 'none';
            }, { passive: true });

            row.addEventListener('touchmove', function (e) {
                if (e.touches.length !== 1) return;
                const dx = e.touches[0].clientX - startX;
                const dy = e.touches[0].clientY - startY;

                if (!locked) {
                    if (Math.abs(dx) > 10 && Math.abs(dx) > Math.abs(dy) * 1.25) {
                        locked = 'x';
                    } else if (Math.abs(dy) > 10) {
                        locked = 'y';
                    }
                }
                if (locked !== 'x') return;

                const allowRight = row.hasAttribute('data-swipe-right');
                const allowLeft = row.hasAttribute('data-swipe-left');
                if ((dx > 0 && !allowRight) || (dx < 0 && !allowLeft)) return;

                currentDx = Math.max(-110, Math.min(110, dx * 0.72));
                row.style.transform = 'translate3d(' + currentDx.toFixed(1) + 'px, 0, 0)';
            }, { passive: true });

            row.addEventListener('touchend', function () {
                row.style.transition = 'transform 0.28s cubic-bezier(0.22, 1, 0.36, 1)';
                row.style.transform = '';
                if (locked === 'x' && Math.abs(currentDx) >= THRESHOLD) {
                    const attr = currentDx > 0 ? 'data-swipe-right' : 'data-swipe-left';
                    const selector = row.getAttribute(attr);
                    if (selector) {
                        const target = row.querySelector(selector) || document.querySelector(selector);
                        if (target) target.click();
                    }
                    row.dispatchEvent(new CustomEvent('pt:swipe', {
                        bubbles: true,
                        detail: { direction: currentDx > 0 ? 'right' : 'left' }
                    }));
                }
                locked = null;
                currentDx = 0;
            }, { passive: true });
        });
    }

    /* ----------------------------------------------------------------------
       07. Hold-to-Confirm ([data-hold-confirm="1000"])
       ---------------------------------------------------------------------- */
    function initHoldToConfirm(rootEl) {
        const scope = rootEl || document;
        scope.querySelectorAll('[data-hold-confirm]').forEach(function (btn) {
            if (btn.dataset.ptHoldInit === '1') return;
            btn.dataset.ptHoldInit = '1';

            const duration = Math.max(350, parseInt(btn.getAttribute('data-hold-confirm') || '900', 10) || 900);
            let rafId = null;
            let startTime = 0;
            let armed = false;

            const reset = function () {
                if (rafId) {
                    cancelAnimationFrame(rafId);
                    rafId = null;
                }
                btn.classList.remove('is-holding');
                btn.style.setProperty('--pt-hold-progress', '0');
            };

            const tick = function (now) {
                const elapsed = now - startTime;
                const progress = Math.min(1, elapsed / duration);
                btn.style.setProperty('--pt-hold-progress', progress.toFixed(3));
                if (progress >= 1) {
                    armed = true;
                    reset();
                    btn.classList.add('is-confirmed');
                    particleBurst(btn);
                    window.setTimeout(function () {
                        btn.classList.remove('is-confirmed');
                        btn.dataset.ptHoldBypass = '1';
                        btn.click();
                        delete btn.dataset.ptHoldBypass;
                    }, 90);
                    return;
                }
                rafId = requestAnimationFrame(tick);
            };

            btn.addEventListener('click', function (e) {
                if (btn.dataset.ptHoldBypass === '1') return;
                if (!armed) {
                    e.preventDefault();
                    e.stopImmediatePropagation();
                }
                armed = false;
            }, true);

            btn.addEventListener('pointerdown', function (e) {
                if (btn.disabled || (e.button !== undefined && e.button !== 0)) return;
                armed = false;
                startTime = performance.now();
                btn.classList.add('is-holding');
                rafId = requestAnimationFrame(tick);
            });

            ['pointerup', 'pointerleave', 'pointercancel'].forEach(function (ev) {
                btn.addEventListener(ev, reset);
            });
        });
    }

    /* ----------------------------------------------------------------------
       08. Selection-Aware Floating Toolbar & 10. Multi-Selection Stacking
       ---------------------------------------------------------------------- */
    function initBulkBarEnhancements() {
        const bars = document.querySelectorAll('.mod-bulk-bar');
        if (!bars.length) return;

        bars.forEach(function (bar) {
            if (bar.dataset.ptBulkInit === '1') return;
            bar.dataset.ptBulkInit = '1';

            const countNode = bar.querySelector('[id$="BulkCount"], .mod-bulk-count');
            const syncCount = function () {
                if (!countNode) return;
                const n = parseInt((countNode.textContent || '0').trim(), 10) || 0;
                bar.classList.toggle('is-multi-stacked', n >= 2);
                bar.classList.toggle('is-floating', n > 0 && window.scrollY > 120);
                if (n > 0 && !REDUCED_MOTION()) {
                    countNode.classList.remove('pt-count-pop');
                    void countNode.offsetWidth;
                    countNode.classList.add('pt-count-pop');
                }
            };

            if (countNode) {
                new MutationObserver(syncCount).observe(countNode, {
                    childList: true,
                    characterData: true,
                    subtree: true
                });
            }

            window.addEventListener('scroll', function () {
                const visible = bar.style.display !== 'none' && !bar.hidden;
                bar.classList.toggle('is-floating', visible && window.scrollY > 120);
            }, { passive: true });

            syncCount();
        });
    }

    /* ----------------------------------------------------------------------
       09. Particle Burst Feedback
       ---------------------------------------------------------------------- */
    function particleBurst(targetEl, options) {
        if (!targetEl || REDUCED_MOTION() || typeof Element.prototype.animate !== 'function') return;
        const opts = options || {};
        const count = opts.count || 10;
        const rect = targetEl.getBoundingClientRect();
        const cx = rect.left + rect.width / 2;
        const cy = rect.top + rect.height / 2;

        const styles = getComputedStyle(document.documentElement);
        const accent = styles.getPropertyValue('--accent-color').trim() || styles.getPropertyValue('--bs-primary').trim();
        const success = styles.getPropertyValue('--bs-success').trim() || accent;
        const colors = opts.colors || [accent, success];

        for (let i = 0; i < count; i++) {
            const dot = document.createElement('span');
            dot.className = 'pt-particle';
            dot.style.left = cx + 'px';
            dot.style.top = cy + 'px';
            dot.style.background = colors[i % colors.length];
            document.body.appendChild(dot);

            const angle = (Math.PI * 2 * i) / count + (Math.random() - 0.5) * 0.4;
            const dist = 18 + Math.random() * 22;
            const tx = Math.cos(angle) * dist;
            const ty = Math.sin(angle) * dist - 4;

            const anim = dot.animate([
                { transform: 'translate(-50%, -50%) scale(1)', opacity: 1 },
                { transform: 'translate(calc(-50% + ' + tx.toFixed(1) + 'px), calc(-50% + ' + ty.toFixed(1) + 'px)) scale(0.2)', opacity: 0 }
            ], {
                duration: 420 + Math.random() * 120,
                easing: 'cubic-bezier(0.22, 1, 0.36, 1)',
                fill: 'forwards'
            });

            anim.onfinish = function () {
                dot.remove();
            };
        }
    }

    function initBurstTriggers() {
        document.addEventListener('change', function (e) {
            const cb = e.target;
            if (!cb || cb.type !== 'checkbox' || !cb.checked) return;
            if (cb.classList.contains('todo-item-row__check') || cb.hasAttribute('data-burst')) {
                particleBurst(cb);
            }
        }, { passive: true });

        document.addEventListener('click', function (e) {
            const btn = e.target && e.target.closest ? e.target.closest('[data-burst]') : null;
            if (btn && btn.type !== 'checkbox') {
                particleBurst(btn);
            }
        }, { passive: true });
    }

    /* ----------------------------------------------------------------------
       11. Animated Empty-State Transition (replay on dynamic reveal)
       ---------------------------------------------------------------------- */
    function initEmptyStateTransitions() {
        if (REDUCED_MOTION() || typeof MutationObserver !== 'function') return;
        const replay = function (el) {
            el.style.animation = 'none';
            void el.offsetWidth;
            el.style.animation = '';
        };

        document.querySelectorAll('.mod-empty-state').forEach(function (el) {
            if (el.dataset.ptEmptyInit === '1') return;
            el.dataset.ptEmptyInit = '1';

            let wasHidden = el.hidden || el.style.display === 'none' || el.classList.contains('d-none');
            new MutationObserver(function () {
                const isHidden = el.hidden || el.style.display === 'none' || el.classList.contains('d-none');
                if (wasHidden && !isHidden) {
                    replay(el);
                }
                wasHidden = isHidden;
            }).observe(el, { attributes: true, attributeFilter: ['hidden', 'style', 'class'] });
        });
    }

    /* ----------------------------------------------------------------------
       Bootstrap all micro-interactions
       ---------------------------------------------------------------------- */
    function initAll(rootEl) {
        initInputFeedback(rootEl);
        initElasticOverscroll();
        initSwipeActions(rootEl);
        initHoldToConfirm(rootEl);
        initBulkBarEnhancements();
        initEmptyStateTransitions();
    }

    initBurstTriggers();

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', function () { initAll(document); });
    } else {
        initAll(document);
    }

    window.PrismateamsInteractions = {
        init: initAll,
        animateThemeSwitch: animateThemeSwitch,
        revealContent: revealContent,
        shakeInput: shakeInput,
        particleBurst: particleBurst
    };
})(window, document);
