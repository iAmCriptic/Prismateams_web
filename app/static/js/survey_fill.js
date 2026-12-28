(function () {
    'use strict';

    const i18nEl = document.getElementById('surveyFillI18n');
    const I18N = i18nEl ? JSON.parse(i18nEl.textContent || '{}') : {};
    const WHEEL_I18N = I18N.wheelPicker || {};

    const form = document.getElementById('surveyFillForm');
    const previewRoot = document.getElementById('surveyPreviewContent');
    const container = form || previewRoot;
    if (!container) return;

    const layoutMode = container.dataset.layoutMode || 'scroll';
    const logicEl = document.getElementById('surveyLogicData');
    const rules = logicEl ? JSON.parse(logicEl.textContent || '[]') : [];

    const errorBox = document.getElementById('surveyFillError');
    const prevBtn = document.getElementById('surveyPrevPageBtn');
    const nextBtn = document.getElementById('surveyNextPageBtn');
    const submitBtn = document.getElementById('surveySubmitBtn');
    const progressBar = document.getElementById('surveyProgressBar');
    const pageIndicator = document.getElementById('surveyPageIndicator');

    // Snapshot original required state BEFORE enhancing pickers so ModWheelPicker
    // never binds its unconditional submit trap onto hidden/conditional fields.
    container.querySelectorAll('.survey-public-question').forEach((qEl) => {
        qEl.querySelectorAll('input, textarea, select').forEach((inp) => {
            if (inp.hasAttribute('required') || inp.required || inp.dataset.origRequired === '1') {
                inp.dataset.origRequired = '1';
            }
            if (inp.hasAttribute('data-mod-pill-datetime')) {
                inp.removeAttribute('required');
                inp.required = false;
            }
        });
    });

    // Enhance portal pickers
    if (window.InventoryPillSelect) {
        window.InventoryPillSelect.enhanceAll(container);
    }
    if (window.ModColorPicker) {
        window.ModColorPicker.initAll(container);
    }
    if (typeof window.enhancePillDateTimeInputs === 'function') {
        window.enhancePillDateTimeInputs(container, { i18n: WHEEL_I18N });
    }

    // Live slider output
    container.querySelectorAll('.surveys-slider-fill').forEach((wrap) => {
        const range = wrap.querySelector('input[type="range"]');
        const out = wrap.querySelector('[data-slider-output]');
        if (!range || !out) return;
        const sync = () => { out.textContent = range.value; };
        range.addEventListener('input', sync);
        sync();
    });

    // Star ratings
    container.querySelectorAll('.survey-star-rating').forEach((wrap) => {
        const stars = wrap.querySelectorAll('.survey-star');
        stars.forEach((star, idx) => {
            star.addEventListener('click', () => {
                const input = star.querySelector('input');
                if (input && !input.disabled) input.checked = true;
                stars.forEach((s, i) => {
                    const icon = s.querySelector('i');
                    if (icon) {
                        icon.classList.toggle('bi-star-fill', i <= idx);
                        icon.classList.toggle('bi-star', i > idx);
                    }
                });
                applyLogic();
            });
        });
    });

    function getAnswers() {
        const answers = {};
        container.querySelectorAll('.survey-public-question').forEach((block) => {
            const qid = block.dataset.questionId;
            const type = block.dataset.questionType;
            if (type === 'multiple_choice') {
                answers[qid] = Array.from(block.querySelectorAll('input:checked')).map((i) => i.value);
            } else if (type === 'single_choice' || type === 'rating_stars') {
                const checked = block.querySelector('input:checked');
                answers[qid] = checked ? checked.value : '';
            } else if (type === 'dropdown') {
                const sel = block.querySelector('select');
                answers[qid] = sel ? sel.value : '';
            } else {
                const input = block.querySelector('input, textarea, select');
                answers[qid] = input ? input.value : '';
            }
        });
        return answers;
    }

    function coerceNumber(value) {
        if (value === null || value === undefined || value === '') return null;
        const num = Number(value);
        return Number.isFinite(num) ? num : null;
    }

    function evaluate(operator, answer, expected) {
        const empty = answer === null || answer === undefined || answer === '' || (Array.isArray(answer) && !answer.length);
        if (operator === 'is_empty') return empty;
        if (operator === 'is_not_empty') return !empty;
        if (operator === 'equals') {
            if (Array.isArray(answer)) return answer.map(String).includes(String(expected));
            return String(answer) === String(expected);
        }
        if (operator === 'not_equals') return !evaluate('equals', answer, expected);
        if (operator === 'contains') {
            if (answer == null) return false;
            if (Array.isArray(answer)) return answer.some((item) => String(item).includes(String(expected)));
            return String(answer).includes(String(expected));
        }
        if (operator === 'one_of') {
            const options = Array.isArray(expected) ? expected : [expected];
            const optionSet = options.map(String);
            if (Array.isArray(answer)) return answer.some((item) => optionSet.includes(String(item)));
            return optionSet.includes(String(answer));
        }
        if (operator === 'greater_than' || operator === 'less_than') {
            const aNum = coerceNumber(Array.isArray(answer) ? answer[0] : answer);
            const eNum = coerceNumber(expected);
            if (aNum == null || eNum == null) return false;
            return operator === 'greater_than' ? aNum > eNum : aNum < eNum;
        }
        return false;
    }

    let hiddenPages = new Set();
    let hiddenQuestions = new Set();
    let gotoPageId = null;

    function computeLogic() {
        hiddenPages = new Set();
        hiddenQuestions = new Set();
        gotoPageId = null;
        if (!rules.length) return;
        const answers = getAnswers();
        rules.forEach((rule) => {
            const ans = answers[String(rule.source_question_id)];
            if (!evaluate(rule.operator, ans, rule.value)) return;
            if (rule.action === 'hide_question' && rule.target_question_id) {
                hiddenQuestions.add(String(rule.target_question_id));
            }
            if (rule.action === 'show_question' && rule.target_question_id) {
                hiddenQuestions.delete(String(rule.target_question_id));
            }
            if (rule.action === 'skip_page' && rule.target_page_id) {
                hiddenPages.add(String(rule.target_page_id));
            }
            if (rule.action === 'goto_page' && rule.target_page_id && !gotoPageId) {
                gotoPageId = String(rule.target_page_id);
            }
        });
    }

    function applyLogic() {
        computeLogic();
        container.querySelectorAll('.survey-public-page').forEach((pageEl) => {
            const pid = pageEl.dataset.pageId;
            const pageHidden = hiddenPages.has(pid);
            pageEl.dataset.logicHidden = pageHidden ? '1' : '0';
            if (layoutMode !== 'pages') {
                pageEl.classList.toggle('d-none', pageHidden);
            }
            pageEl.querySelectorAll('.survey-public-question').forEach((qEl) => {
                const qid = qEl.dataset.questionId;
                const isHidden = pageHidden || hiddenQuestions.has(qid);
                qEl.classList.toggle('d-none', isHidden);
                qEl.querySelectorAll('input, textarea, select').forEach((inp) => {
                    if (isHidden) {
                        inp.disabled = true;
                        inp.removeAttribute('required');
                    } else {
                        inp.disabled = false;
                        if (inp.dataset.origRequired === '1' && !inp.hasAttribute('data-mod-pill-datetime')) {
                            inp.setAttribute('required', 'required');
                        }
                    }
                    const dtWrap = inp.closest('.mod-pill-datetime');
                    if (dtWrap) {
                        const dtTrigger = dtWrap.querySelector('.mod-pill-datetime__trigger');
                        if (dtTrigger) dtTrigger.disabled = isHidden;
                    }
                });
            });
        });
        if (layoutMode === 'pages') {
            renderActivePage();
        }
    }

    // Client-side multi-page stepping
    const pages = Array.from(container.querySelectorAll('.survey-public-page'));
    let activePageIdx = 0;

    function visiblePageIndices() {
        return pages
            .map((p, i) => (p.dataset.logicHidden === '1' ? -1 : i))
            .filter((i) => i >= 0);
    }

    function renderActivePage() {
        if (layoutMode !== 'pages' || !pages.length) return;
        const vis = visiblePageIndices();
        if (!vis.length) return;
        if (!vis.includes(activePageIdx)) {
            activePageIdx = vis[0];
        }
        pages.forEach((p, i) => {
            p.classList.toggle('d-none', i !== activePageIdx);
        });
        const pos = vis.indexOf(activePageIdx);
        const total = vis.length;

        if (prevBtn) prevBtn.classList.toggle('d-none', pos <= 0);
        if (nextBtn) nextBtn.classList.toggle('d-none', pos >= total - 1);
        if (submitBtn) submitBtn.classList.toggle('d-none', pos < total - 1);

        if (progressBar) {
            const pct = Math.round(((pos + 1) / total) * 100);
            progressBar.style.width = `${pct}%`;
        }
        if (pageIndicator && I18N.page_indicator) {
            pageIndicator.textContent = I18N.page_indicator
                .replace('{current}', String(pos + 1))
                .replace('{total}', String(total));
        }
    }

    function hideError() {
        if (!errorBox) return;
        errorBox.classList.add('d-none');
        errorBox.textContent = '';
    }

    function showError(msg) {
        if (!errorBox) return;
        errorBox.textContent = msg || I18N.required_error || 'Required fields missing.';
        errorBox.classList.remove('d-none');
        errorBox.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }

    function validateScope(scopeEl) {
        if (!scopeEl) return true;
        const questions = Array.from(scopeEl.querySelectorAll('.survey-public-question')).filter(
            (q) => !q.classList.contains('d-none')
        );
        for (const qEl of questions) {
            const qtype = qEl.dataset.questionType;
            if (qtype === 'multiple_choice') {
                const group = qEl.querySelector('[data-required-group="1"]');
                if (group && !group.querySelector('input:checked')) {
                    return false;
                }
                continue;
            }
            if (qtype === 'single_choice' || qtype === 'rating_stars') {
                const reqInputs = Array.from(qEl.querySelectorAll('input[data-orig-required="1"]'));
                if (reqInputs.length && !qEl.querySelector('input:checked')) {
                    return false;
                }
                continue;
            }
            const controls = Array.from(qEl.querySelectorAll('input, textarea, select')).filter((el) => !el.disabled);
            for (const ctrl of controls) {
                const isReq = ctrl.dataset.origRequired === '1' || ctrl.required;
                if (isReq && !String(ctrl.value || '').trim()) {
                    return false;
                }
                if (ctrl.type !== 'hidden' && typeof ctrl.checkValidity === 'function' && !ctrl.checkValidity()) {
                    return false;
                }
            }
        }
        return true;
    }

    if (prevBtn) {
        prevBtn.addEventListener('click', () => {
            hideError();
            const vis = visiblePageIndices();
            const pos = vis.indexOf(activePageIdx);
            if (pos > 0) {
                activePageIdx = vis[pos - 1];
                renderActivePage();
            }
        });
    }

    if (nextBtn) {
        nextBtn.addEventListener('click', () => {
            hideError();
            const currentPageEl = pages[activePageIdx];
            if (!validateScope(currentPageEl)) {
                showError(I18N.required_error);
                return;
            }
            computeLogic();
            if (gotoPageId) {
                const jumpIdx = pages.findIndex((p) => p.dataset.pageId === gotoPageId);
                if (jumpIdx > activePageIdx && pages[jumpIdx].dataset.logicHidden !== '1') {
                    activePageIdx = jumpIdx;
                    renderActivePage();
                    return;
                }
            }
            const vis = visiblePageIndices();
            const pos = vis.indexOf(activePageIdx);
            if (pos >= 0 && pos < vis.length - 1) {
                activePageIdx = vis[pos + 1];
                renderActivePage();
            }
        });
    }

    if (form) {
        form.addEventListener('submit', (e) => {
            hideError();
            applyLogic();
            if (layoutMode === 'pages') {
                const currentPageEl = pages[activePageIdx];
                if (!validateScope(currentPageEl)) {
                    e.preventDefault();
                    showError(I18N.required_error);
                    return;
                }
            }
            for (const p of pages) {
                if (p.dataset.logicHidden === '1') continue;
                if (!validateScope(p)) {
                    e.preventDefault();
                    if (layoutMode === 'pages') {
                        activePageIdx = pages.indexOf(p);
                        renderActivePage();
                    }
                    showError(I18N.required_error);
                    return;
                }
            }
        });
        form.addEventListener('input', applyLogic);
        form.addEventListener('change', applyLogic);
    }

    applyLogic();
    if (layoutMode === 'pages') {
        renderActivePage();
    }
})();
