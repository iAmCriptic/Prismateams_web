(function () {
    'use strict';

    const root = document.getElementById('surveyResultsRoot');
    if (!root) return;

    const STORAGE_KEY = 'surveysResultsChartMode';
    const tabButtons = root.querySelectorAll('[data-results-tab]');
    const tabPanels = root.querySelectorAll('[data-results-panel]');
    const globalModeBtns = root.querySelectorAll('[data-global-chart-mode]');
    const globalModeGroup = document.getElementById('globalChartModeGroup');

    function setActiveTab(tabName) {
        tabButtons.forEach((btn) => {
            const active = btn.getAttribute('data-results-tab') === tabName;
            btn.classList.toggle('is-active', active);
            btn.setAttribute('aria-selected', active ? 'true' : 'false');
        });
        tabPanels.forEach((panel) => {
            const match = panel.getAttribute('data-results-panel') === tabName;
            panel.classList.toggle('d-none', !match);
        });
        if (globalModeGroup) {
            globalModeGroup.classList.toggle('d-none', tabName !== 'summary');
        }
    }

    tabButtons.forEach((btn) => {
        btn.addEventListener('click', () => {
            setActiveTab(btn.getAttribute('data-results-tab'));
        });
    });

    function setHostChartMode(hostEl, mode) {
        if (!hostEl) return;
        hostEl.setAttribute('data-chart-mode', mode);
        hostEl.querySelectorAll('[data-chart-view]').forEach((viewEl) => {
            viewEl.classList.toggle('d-none', viewEl.getAttribute('data-chart-view') !== mode);
        });
        const card = hostEl.closest('[data-question-stat-card]');
        if (card) {
            card.querySelectorAll('[data-local-chart-mode]').forEach((btn) => {
                const active = btn.getAttribute('data-local-chart-mode') === mode;
                btn.classList.toggle('is-active', active);
                btn.setAttribute('aria-pressed', active ? 'true' : 'false');
            });
        }
    }

    function setGlobalChartMode(mode) {
        globalModeBtns.forEach((btn) => {
            const active = btn.getAttribute('data-global-chart-mode') === mode;
            btn.classList.toggle('is-active', active);
            btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        });
        root.querySelectorAll('[data-chart-host]').forEach((hostEl) => {
            setHostChartMode(hostEl, mode);
        });
        try {
            window.localStorage.setItem(STORAGE_KEY, mode);
        } catch (_) {}
    }

    globalModeBtns.forEach((btn) => {
        btn.addEventListener('click', () => {
            setGlobalChartMode(btn.getAttribute('data-global-chart-mode'));
        });
    });

    root.querySelectorAll('[data-local-chart-mode]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const card = btn.closest('[data-question-stat-card]');
            const hostEl = card ? card.querySelector('[data-chart-host]') : null;
            setHostChartMode(hostEl, btn.getAttribute('data-local-chart-mode'));
        });
    });

    try {
        const saved = window.localStorage.getItem(STORAGE_KEY);
        if (saved === 'pie' || saved === 'bar' || saved === 'list') {
            setGlobalChartMode(saved);
        }
    } catch (_) {}
})();
