(function () {
    'use strict';

    const root = document.getElementById('surveyBuilder');
    if (!root) return;

    const dataEl = document.getElementById('surveyStructureData');
    const i18nEl = document.getElementById('surveyBuilderI18n');
    const I18N = i18nEl ? JSON.parse(i18nEl.textContent || '{}') : {};
    const TYPE_LABELS = I18N.types || {};
    const LOGIC_I18N = I18N.logic || {};
    const WHEEL_I18N = I18N.wheelPicker || {};

    let structure = JSON.parse(dataEl?.textContent || '{}');
    let saveTimer = null;
    let tempIdCounter = -1;
    let editingLogicIdx = null;
    let startsAtApi = null;
    let endsAtApi = null;
    let isSyncingFromServer = false;

    const DEFAULT_ACCENT_HEX = '#3b82f6';
    const ALL_TYPES = [
        'short_text',
        'long_text',
        'number',
        'slider',
        'single_choice',
        'multiple_choice',
        'dropdown',
        'rating_stars',
        'file_upload',
        'date',
        'time',
        'datetime',
        'color',
        'url',
        'email',
    ];

    const els = {
        pages: document.getElementById('surveyPagesContainer'),
        title: document.getElementById('surveyTitleInput'),
        toolbarTitle: document.getElementById('surveyToolbarTitle'),
        desc: document.getElementById('surveyDescInput'),
        addPage: document.getElementById('surveyAddPageBtn'),
        saveStatus: document.getElementById('surveySaveStatus'),
        isActive: document.getElementById('settingIsActive'),
        isAnonymous: document.getElementById('settingIsAnonymous'),
        anonymousHint: document.getElementById('settingAnonymousHint'),
        onePerUser: document.getElementById('settingOnePerUser'),
        layoutMode: document.getElementById('settingLayoutMode'),
        requireEmail: document.getElementById('settingRequireEmail'),
        onePerEmail: document.getElementById('settingOnePerEmail'),
        allowEdit: document.getElementById('settingAllowEdit'),
        startsAt: document.getElementById('settingStartsAt'),
        endsAt: document.getElementById('settingEndsAt'),
        themeColorEnabled: document.getElementById('settingThemeColorEnabled'),
        themeColorRow: document.getElementById('settingThemeColorRow'),
        themeColor: document.getElementById('settingThemeColor'),
        themeColorReset: document.getElementById('settingThemeColorReset'),
        progressBar: document.getElementById('settingProgressBar'),
        shuffle: document.getElementById('settingShuffle'),
        confirmMsg: document.getElementById('settingConfirmMsg'),
        anotherLink: document.getElementById('settingAnotherLink'),
        disableAutosave: document.getElementById('settingDisableAutosave'),
        publicFill: document.getElementById('settingPublicFill'),
        publicLink: document.getElementById('publicLinkInput'),
        publicLinkGroup: document.getElementById('publicLinkGroup'),
        copyLink: document.getElementById('copyPublicLinkBtn'),
        headerInput: document.getElementById('surveyHeaderInput'),
    };

    function t(key, fallback) {
        return I18N[key] || fallback || key;
    }

    function fmt(template, vars) {
        let out = String(template || '');
        Object.entries(vars || {}).forEach(([k, v]) => {
            out = out.replaceAll(`{${k}}`, String(v ?? ''));
        });
        return out;
    }

    function tempId() {
        return tempIdCounter--;
    }

    function questionTypesList() {
        const list = Array.isArray(structure.question_types) && structure.question_types.length
            ? structure.question_types
            : ALL_TYPES;
        return list;
    }

    function isChoiceType(type) {
        return type === 'single_choice' || type === 'multiple_choice' || type === 'dropdown';
    }

    function defaultConfig(type) {
        if (type === 'slider') return { min: 0, max: 100, step: 1 };
        if (type === 'rating_stars') return { max_stars: 5 };
        if (isChoiceType(type)) {
            return {
                options: [
                    { id: '1', label: fmt(t('option_placeholder', 'Option {num}'), { num: 1 }) },
                    { id: '2', label: fmt(t('option_placeholder', 'Option {num}'), { num: 2 }) },
                ],
            };
        }
        if (type === 'file_upload') return { allowed_extensions: ['pdf', 'png', 'jpg', 'jpeg'], max_size_mb: 10 };
        if (type === 'color') return { default_color: DEFAULT_ACCENT_HEX };
        return {};
    }

    function syncThemeColorUI(hex) {
        const hasColor = Boolean(hex && /^#[0-9a-fA-F]{6}$/.test(String(hex).trim()));
        if (els.themeColorEnabled) els.themeColorEnabled.checked = hasColor;
        if (els.themeColorRow) els.themeColorRow.classList.toggle('d-none', !hasColor);
        if (els.themeColor) {
            els.themeColor.value = hasColor ? String(hex).trim().toLowerCase() : DEFAULT_ACCENT_HEX;
        }
    }

    function syncSettingsFromStructure() {
        isSyncingFromServer = true;
        try {
            const s = structure.settings || {};
            const hasSubmitted = Boolean(structure.has_submitted_responses) || root.dataset.hasSubmitted === '1';

            if (els.isActive) {
                els.isActive.checked = structure.is_active !== false;
            }
            const isAnon = structure.is_anonymous !== undefined ? Boolean(structure.is_anonymous) : Boolean(s.is_anonymous);
            if (els.isAnonymous) {
                els.isAnonymous.checked = isAnon;
                els.isAnonymous.disabled = hasSubmitted;
            }
            if (els.anonymousHint && hasSubmitted) {
                els.anonymousHint.textContent = t('anonymity_locked', els.anonymousHint.textContent);
            }
            if (els.onePerUser) els.onePerUser.checked = !!s.one_response_per_user;
            if (els.layoutMode) {
                els.layoutMode.value = structure.layout_mode || 'scroll';
                window.InventoryPillSelect?.sync?.(els.layoutMode);
            }
            if (els.requireEmail) els.requireEmail.checked = !!s.require_email_verification;
            if (els.onePerEmail) els.onePerEmail.checked = !!s.one_response_per_email;
            if (els.allowEdit) els.allowEdit.checked = !!s.allow_edit_response;
            if (els.startsAt) {
                const val = s.starts_at || '';
                if ((els.startsAt.value || '') !== val) {
                    if (startsAtApi) startsAtApi.setValue(val);
                    else els.startsAt.value = val;
                }
            }
            if (els.endsAt) {
                const val = s.ends_at || '';
                if ((els.endsAt.value || '') !== val) {
                    if (endsAtApi) endsAtApi.setValue(val);
                    else els.endsAt.value = val;
                }
            }
            syncThemeColorUI(s.theme_color || '');
            if (els.progressBar) els.progressBar.checked = s.show_progress_bar !== false;
            if (els.shuffle) els.shuffle.checked = !!s.shuffle_questions;
            if (els.confirmMsg) els.confirmMsg.value = s.confirmation_message || '';
            if (els.anotherLink) els.anotherLink.checked = s.show_submit_another_link !== false;
            if (els.disableAutosave) els.disableAutosave.checked = !!s.disable_autosave;
        } finally {
            isSyncingFromServer = false;
        }
    }

    function syncStructureFromSettings() {
        const existingSettings = structure.settings || {};
        const pageUi = existingSettings.page_ui;
        const themeEnabled = els.themeColorEnabled ? els.themeColorEnabled.checked : false;
        const themeColor = themeEnabled && els.themeColor ? els.themeColor.value : '';

        structure.layout_mode = els.layoutMode ? els.layoutMode.value : 'scroll';
        if (els.isActive) structure.is_active = Boolean(els.isActive.checked);
        if (els.isAnonymous && !els.isAnonymous.disabled) {
            structure.is_anonymous = Boolean(els.isAnonymous.checked);
        }

        structure.settings = {
            ...existingSettings,
            is_anonymous: Boolean(structure.is_anonymous),
            one_response_per_user: els.onePerUser?.checked || false,
            require_email_verification: els.requireEmail?.checked || false,
            one_response_per_email: els.onePerEmail?.checked || false,
            allow_edit_response: els.allowEdit?.checked || false,
            starts_at: (els.startsAt?.value || '').trim(),
            ends_at: (els.endsAt?.value || '').trim(),
            theme_color: themeColor,
            show_progress_bar: els.progressBar?.checked !== false,
            shuffle_questions: els.shuffle?.checked || false,
            confirmation_message: els.confirmMsg?.value || t('confirmation_default', ''),
            show_submit_another_link: els.anotherLink?.checked !== false,
            disable_autosave: els.disableAutosave?.checked || false,
        };
        if (pageUi) structure.settings.page_ui = pageUi;
    }

    function syncPageUiFromSettings() {
        const pageUi = (structure.settings || {}).page_ui || {};
        (structure.pages || []).forEach((page) => {
            if (page.show_title !== undefined || page.show_description !== undefined) {
                page.show_title = !!page.show_title;
                page.show_description = !!page.show_description;
            } else {
                const ui = pageUi[String(page.id)] || {};
                page.show_title = !!ui.show_title;
                page.show_description = !!ui.show_description;
            }
        });
    }

    function syncPageUiToSettings() {
        const pageUi = {};
        (structure.pages || []).forEach((page) => {
            pageUi[String(page.id)] = {
                show_title: !!page.show_title,
                show_description: !!page.show_description,
            };
        });
        structure.settings = structure.settings || {};
        structure.settings.page_ui = pageUi;
    }

    function buildAddMenu(page) {
        const menu = document.createElement('ul');
        menu.className = 'dropdown-menu mod-dropdown-menu';

        questionTypesList().forEach((type) => {
            const li = document.createElement('li');
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'dropdown-item';
            btn.textContent = TYPE_LABELS[type] || type;
            btn.addEventListener('click', () => addQuestion(type, page.id));
            li.appendChild(btn);
            menu.appendChild(li);
        });

        if (!page.show_title || !page.show_description) {
            const divider = document.createElement('li');
            divider.innerHTML = '<hr class="dropdown-divider">';
            menu.appendChild(divider);
        }

        if (!page.show_title) {
            const titleLi = document.createElement('li');
            const titleBtn = document.createElement('button');
            titleBtn.type = 'button';
            titleBtn.className = 'dropdown-item';
            titleBtn.innerHTML = `<i class="bi bi-type-h1 me-2" aria-hidden="true"></i><span>${escapeHtml(t('add_page_title', 'Titel hinzufügen'))}</span>`;
            titleBtn.addEventListener('click', () => enablePageTitle(page));
            titleLi.appendChild(titleBtn);
            menu.appendChild(titleLi);
        }

        if (!page.show_description) {
            const descLi = document.createElement('li');
            const descBtn = document.createElement('button');
            descBtn.type = 'button';
            descBtn.className = 'dropdown-item';
            descBtn.innerHTML = `<i class="bi bi-text-paragraph me-2" aria-hidden="true"></i><span>${escapeHtml(t('add_page_desc', 'Beschreibung hinzufügen'))}</span>`;
            descBtn.addEventListener('click', () => enablePageDescription(page));
            descLi.appendChild(descBtn);
            menu.appendChild(descLi);
        }

        return menu;
    }

    function renderPageAddActions(page) {
        const actions = document.createElement('div');
        actions.className = 'surveys-page-actions';

        const dropdown = document.createElement('div');
        dropdown.className = 'dropdown';

        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn btn-sm mod-pill-btn mod-pill-btn--accent dropdown-toggle';
        btn.setAttribute('data-bs-toggle', 'dropdown');
        btn.setAttribute('data-bs-popper-config', '{"strategy":"fixed"}');
        btn.setAttribute('aria-expanded', 'false');
        btn.innerHTML = `<i class="bi bi-plus-lg" aria-hidden="true"></i><span>${escapeHtml(t('add_question', 'Frage hinzufügen'))}</span>`;

        dropdown.appendChild(btn);
        dropdown.appendChild(buildAddMenu(page));
        actions.appendChild(dropdown);
        return actions;
    }

    function enablePageTitle(page, focus) {
        page.show_title = true;
        renderPages();
        scheduleSave();
        if (focus !== false) {
            requestAnimationFrame(() => {
                const input = document.querySelector(`[data-page-title-id="${page.id}"]`);
                if (input) input.focus();
            });
        }
    }

    function enablePageDescription(page, focus) {
        page.show_description = true;
        renderPages();
        scheduleSave();
        if (focus !== false) {
            requestAnimationFrame(() => {
                const input = document.querySelector(`[data-page-desc-id="${page.id}"]`);
                if (input) input.focus();
            });
        }
    }

    function cleanupOrphanPopovers() {
        document.querySelectorAll('body > .mod-pill-datetime__panel').forEach((p) => {
            if (p._pillDtWrap && !p._pillDtWrap.isConnected) p.remove();
        });
        document.querySelectorAll('body > .mod-pill-select__menu').forEach((m) => {
            if (!m.closest('.mod-pill-select')) m.remove();
        });
    }

    function enhancePortalWidgets(scope) {
        if (!scope) return;
        cleanupOrphanPopovers();
        if (window.InventoryPillSelect) {
            window.InventoryPillSelect.enhanceAll(scope);
        }
        if (window.ModColorPicker) {
            window.ModColorPicker.initAll(scope);
        }
        if (typeof window.enhancePillDateTimeInputs === 'function') {
            window.enhancePillDateTimeInputs(scope, { i18n: WHEEL_I18N });
        }
    }

    function renderPages() {
        if (!els.pages) return;
        els.pages.innerHTML = '';
        const pagesList = structure.pages || [];

        pagesList.forEach((page, pIdx) => {
            const pageEl = document.createElement('div');
            pageEl.className = 'surveys-page-card';
            pageEl.dataset.pageId = page.id;

            const header = document.createElement('div');
            header.className = 'surveys-page-header';
            const pageLabel = document.createElement('span');
            pageLabel.className = 'surveys-page-label';
            pageLabel.textContent = fmt(t('page_label', 'Seite {num}'), { num: pIdx + 1 });
            header.appendChild(pageLabel);

            if (pagesList.length > 1) {
                const spacer = document.createElement('span');
                spacer.className = 'flex-grow-1';
                header.appendChild(spacer);
                const delPageBtn = document.createElement('button');
                delPageBtn.type = 'button';
                delPageBtn.className = 'btn btn-sm mod-pill-btn mod-pill-btn--ghost text-danger surveys-page-del-btn';
                delPageBtn.title = t('delete_page', 'Seite entfernen');
                delPageBtn.setAttribute('aria-label', t('delete_page', 'Seite entfernen'));
                delPageBtn.innerHTML = '<i class="bi bi-trash" aria-hidden="true"></i>';
                delPageBtn.addEventListener('click', () => {
                    structure.pages = structure.pages.filter((p) => p.id !== page.id);
                    renderPages();
                    renderLogicRules();
                    scheduleSave();
                });
                header.appendChild(delPageBtn);
            }
            pageEl.appendChild(header);

            if (page.show_title) {
                const titleWrap = document.createElement('div');
                titleWrap.className = 'surveys-page-title-wrap';
                const titleInput = document.createElement('input');
                titleInput.type = 'text';
                titleInput.className = 'form-control surveys-page-title-input';
                titleInput.dataset.pageTitleId = page.id;
                titleInput.maxLength = 255;
                titleInput.value = page.title || '';
                titleInput.placeholder = t('page_title_placeholder', 'Seitentitel');
                titleInput.addEventListener('input', () => {
                    page.title = titleInput.value;
                    scheduleSave();
                });
                titleWrap.appendChild(titleInput);
                pageEl.appendChild(titleWrap);
            }

            if (page.show_description) {
                const descWrap = document.createElement('div');
                descWrap.className = 'surveys-page-desc-wrap';
                const descInput = document.createElement('textarea');
                descInput.className = 'form-control surveys-page-desc-input';
                descInput.dataset.pageDescId = page.id;
                descInput.rows = 2;
                descInput.value = page.description || '';
                descInput.placeholder = t('page_desc_placeholder', 'Seitenbeschreibung');
                descInput.addEventListener('input', () => {
                    page.description = descInput.value;
                    scheduleSave();
                });
                descWrap.appendChild(descInput);
                pageEl.appendChild(descWrap);
            }

            const qList = document.createElement('div');
            qList.className = 'surveys-questions-list';
            (page.questions || []).forEach((q, qIdx) => {
                qList.appendChild(renderQuestionCard(page, q, qIdx));
            });
            pageEl.appendChild(qList);
            pageEl.appendChild(renderPageAddActions(page));
            els.pages.appendChild(pageEl);
        });

        bindDnD();
        enhancePortalWidgets(els.pages);
    }

    function renderQuestionCard(page, q) {
        const card = document.createElement('div');
        card.className = 'surveys-question-card';
        card.dataset.questionId = q.id;
        card.dataset.pageId = page.id;

        const toolbar = document.createElement('div');
        toolbar.className = 'surveys-question-toolbar';

        const dragHandle = document.createElement('span');
        dragHandle.className = 'surveys-question-drag';
        dragHandle.title = t('drag_sort', '');
        dragHandle.setAttribute('aria-hidden', 'true');
        dragHandle.innerHTML = '<i class="bi bi-grip-vertical"></i>';
        toolbar.appendChild(dragHandle);

        const typeSelect = document.createElement('select');
        typeSelect.className = 'form-select form-select-sm surveys-question-type-select';
        typeSelect.setAttribute('data-mod-pill-select', '');
        typeSelect.setAttribute('aria-label', TYPE_LABELS[q.question_type] || q.question_type);
        questionTypesList().forEach((type) => {
            const opt = document.createElement('option');
            opt.value = type;
            opt.textContent = TYPE_LABELS[type] || type;
            if (type === q.question_type) opt.selected = true;
            typeSelect.appendChild(opt);
        });
        typeSelect.addEventListener('change', () => {
            const nextType = typeSelect.value;
            const prevType = q.question_type;
            q.question_type = nextType;
            if (!(isChoiceType(prevType) && isChoiceType(nextType))) {
                q.config = defaultConfig(nextType);
            }
            renderPages();
            renderLogicRules();
            scheduleSave();
        });
        const typeWrap = document.createElement('div');
        typeWrap.className = 'surveys-question-type-wrap';
        typeWrap.appendChild(typeSelect);
        toolbar.appendChild(typeWrap);

        const spacer = document.createElement('span');
        spacer.className = 'surveys-question-toolbar-spacer';
        toolbar.appendChild(spacer);

        const reqLabel = document.createElement('label');
        reqLabel.className = 'surveys-question-required';
        const reqInput = document.createElement('input');
        reqInput.type = 'checkbox';
        reqInput.className = 'form-check-input';
        reqInput.checked = !!q.is_required;
        reqInput.addEventListener('change', () => {
            q.is_required = reqInput.checked;
            scheduleSave();
        });
        reqLabel.appendChild(reqInput);
        const reqSpan = document.createElement('span');
        reqSpan.textContent = t('required_short', 'Pflicht');
        reqLabel.appendChild(reqSpan);
        toolbar.appendChild(reqLabel);

        const delBtn = document.createElement('button');
        delBtn.type = 'button';
        delBtn.className = 'surveys-question-delete';
        delBtn.title = t('delete_question', '');
        delBtn.setAttribute('aria-label', t('delete_question', ''));
        delBtn.innerHTML = '<i class="bi bi-trash" aria-hidden="true"></i>';
        delBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            page.questions = page.questions.filter((x) => x.id !== q.id);
            renderPages();
            renderLogicRules();
            scheduleSave();
        });
        toolbar.appendChild(delBtn);
        card.appendChild(toolbar);

        const inner = document.createElement('div');
        inner.className = 'surveys-question-card-inner';

        const label = document.createElement('input');
        label.type = 'text';
        label.className = 'form-control surveys-question-label-input';
        label.maxLength = 500;
        label.value = q.label || '';
        label.placeholder = t('question_label_placeholder', '');
        label.addEventListener('input', () => {
            q.label = label.value;
            scheduleSave();
        });
        inner.appendChild(label);

        const desc = document.createElement('textarea');
        desc.className = 'form-control surveys-question-desc-input';
        desc.rows = 1;
        desc.value = q.description || '';
        desc.placeholder = t('question_desc_placeholder', '');
        desc.addEventListener('input', () => {
            q.description = desc.value;
            scheduleSave();
        });
        inner.appendChild(desc);

        if (isChoiceType(q.question_type)) {
            inner.appendChild(renderOptionsEditor(q));
        } else if (q.question_type === 'slider') {
            inner.appendChild(renderSliderConfig(q));
        } else if (q.question_type === 'rating_stars') {
            inner.appendChild(renderStarsConfig(q));
        } else if (q.question_type === 'color') {
            inner.appendChild(renderColorConfig(q));
        } else if (q.question_type === 'date' || q.question_type === 'time' || q.question_type === 'datetime') {
            inner.appendChild(renderPickerPreview(q.question_type));
        }

        card.appendChild(inner);
        return card;
    }

    function renderOptionsEditor(q) {
        const wrap = document.createElement('div');
        wrap.className = 'surveys-question-options';
        const title = document.createElement('div');
        title.className = 'surveys-question-options-title';
        title.textContent = t('answer_options', '');
        wrap.appendChild(title);

        if (!q.config) q.config = defaultConfig(q.question_type);
        if (!Array.isArray(q.config.options)) q.config.options = [];
        const isMulti = q.question_type === 'multiple_choice';
        const isDropdown = q.question_type === 'dropdown';

        q.config.options.forEach((opt, idx) => {
            const row = document.createElement('div');
            row.className = 'surveys-option-row';
            const marker = document.createElement('span');
            if (isDropdown) {
                marker.className = 'surveys-option-marker surveys-option-marker--index';
                marker.textContent = `${idx + 1}.`;
            } else {
                marker.className = `surveys-option-marker ${isMulti ? 'surveys-option-marker--check' : 'surveys-option-marker--radio'}`;
            }
            row.appendChild(marker);

            const inp = document.createElement('input');
            inp.type = 'text';
            inp.className = 'form-control mod-pill-input';
            inp.maxLength = 255;
            inp.value = opt.label || '';
            inp.placeholder = fmt(t('option_placeholder', 'Option {num}'), { num: idx + 1 });
            inp.addEventListener('input', () => {
                opt.label = inp.value;
                opt.id = opt.id || String(idx + 1);
                scheduleSave();
            });
            row.appendChild(inp);

            if (q.config.options.length > 1) {
                const removeBtn = document.createElement('button');
                removeBtn.type = 'button';
                removeBtn.className = 'surveys-option-remove';
                removeBtn.title = t('option_remove', '');
                removeBtn.setAttribute('aria-label', t('option_remove', ''));
                removeBtn.innerHTML = '<i class="bi bi-x-lg" aria-hidden="true"></i>';
                removeBtn.addEventListener('click', () => {
                    q.config.options.splice(idx, 1);
                    renderPages();
                    scheduleSave();
                });
                row.appendChild(removeBtn);
            }
            wrap.appendChild(row);
        });

        const addOpt = document.createElement('button');
        addOpt.type = 'button';
        addOpt.className = 'btn btn-sm mod-pill-btn mod-pill-btn--ghost surveys-option-add';
        addOpt.innerHTML = `<i class="bi bi-plus-circle me-1" aria-hidden="true"></i><span>${escapeHtml(t('option_add', ''))}</span>`;
        addOpt.addEventListener('mousedown', (e) => e.stopPropagation());
        addOpt.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            if (!q.config) q.config = defaultConfig(q.question_type);
            if (!q.config.options) q.config.options = [];
            const nextNum = q.config.options.length + 1;
            q.config.options.push({
                id: String(Date.now()) + '_' + nextNum,
                label: fmt(t('option_placeholder', 'Option {num}'), { num: nextNum }),
            });
            renderPages();
            scheduleSave();
        });
        wrap.appendChild(addOpt);
        return wrap;
    }

    function renderSliderConfig(q) {
        if (!q.config) q.config = defaultConfig('slider');
        const wrap = document.createElement('div');
        wrap.className = 'surveys-slider-config';
        const labels = {
            min: t('slider_min', 'Minimum'),
            max: t('slider_max', 'Maximum'),
            step: t('slider_step', 'Schritt'),
        };
        ['min', 'max', 'step'].forEach((key) => {
            const col = document.createElement('div');
            const lbl = document.createElement('label');
            lbl.className = 'form-label';
            lbl.textContent = labels[key] || key;
            const inp = document.createElement('input');
            inp.type = 'number';
            inp.className = 'form-control form-control-sm mod-pill-input';
            inp.dataset.key = key;
            inp.value = q.config[key] ?? '';
            inp.addEventListener('input', (e) => {
                q.config[key] = e.target.value === '' ? null : Number(e.target.value);
                scheduleSave();
            });
            col.appendChild(lbl);
            col.appendChild(inp);
            wrap.appendChild(col);
        });
        return wrap;
    }

    function renderStarsConfig(q) {
        if (!q.config) q.config = defaultConfig('rating_stars');
        const wrap = document.createElement('div');
        wrap.className = 'surveys-question-config-row';
        const lbl = document.createElement('label');
        lbl.className = 'form-label small fw-semibold mb-0';
        lbl.textContent = t('max_stars', 'Sterne (1–10)');
        const inp = document.createElement('input');
        inp.type = 'number';
        inp.className = 'form-control form-control-sm mod-pill-input surveys-stars-count-input';
        inp.min = '1';
        inp.max = '10';
        inp.value = String(q.config.max_stars || 5);
        inp.addEventListener('input', () => {
            const val = Math.max(1, Math.min(10, parseInt(inp.value || '5', 10) || 5));
            q.config.max_stars = val;
            scheduleSave();
        });
        wrap.appendChild(lbl);
        wrap.appendChild(inp);
        return wrap;
    }

    function renderColorConfig(q) {
        if (!q.config) q.config = defaultConfig('color');
        const wrap = document.createElement('div');
        wrap.className = 'surveys-question-config-row';
        const lbl = document.createElement('label');
        lbl.className = 'form-label small fw-semibold mb-0';
        lbl.textContent = t('default_color', 'Standardfarbe');
        const inp = document.createElement('input');
        inp.type = 'color';
        inp.className = 'surveys-q-default-color';
        inp.value = q.config.default_color || DEFAULT_ACCENT_HEX;
        inp.addEventListener('change', () => {
            q.config.default_color = inp.value;
            scheduleSave();
        });
        wrap.appendChild(lbl);
        wrap.appendChild(inp);
        return wrap;
    }

    function renderPickerPreview(type) {
        const wrap = document.createElement('div');
        wrap.className = 'surveys-picker-preview';
        const hint = document.createElement('div');
        hint.className = 'small text-muted mb-1';
        hint.textContent = t('picker_preview_hint', '');
        const inp = document.createElement('input');
        inp.type = 'text';
        inp.className = 'form-control form-control-sm mod-pill-input';
        inp.setAttribute('data-mod-pill-datetime', '');
        if (type === 'date') {
            inp.setAttribute('data-date-only', 'true');
            inp.placeholder = t('pick_date', '');
        } else if (type === 'time') {
            inp.setAttribute('data-time-only', 'true');
            inp.placeholder = t('pick_time', '');
        } else {
            inp.placeholder = t('pick_datetime', '');
        }
        wrap.appendChild(hint);
        wrap.appendChild(inp);
        return wrap;
    }

    function addQuestion(type, pageId) {
        if (!structure.pages || !structure.pages.length) {
            structure.pages = [{
                id: tempId(),
                title: fmt(t('page_label', 'Seite {num}'), { num: 1 }),
                page_order: 0,
                questions: [],
                show_title: false,
                show_description: false,
            }];
        }
        const page = structure.pages.find((p) => p.id === pageId) || structure.pages[structure.pages.length - 1];
        page.questions = page.questions || [];
        page.questions.push({
            id: tempId(),
            question_type: type,
            label: t('new_question_default', 'Neue Frage'),
            description: '',
            is_required: false,
            question_order: page.questions.length,
            config: defaultConfig(type),
        });
        renderPages();
        scheduleSave();
    }

    function addPage() {
        structure.pages = structure.pages || [];
        structure.pages.push({
            id: tempId(),
            title: fmt(t('page_label', 'Seite {num}'), { num: structure.pages.length + 1 }),
            description: '',
            page_order: structure.pages.length,
            questions: [],
            show_title: false,
            show_description: false,
        });
        renderPages();
        scheduleSave();
    }

    function bindDnD() {
        let dragged = null;

        document.querySelectorAll('.surveys-question-card').forEach((card) => {
            const handle = card.querySelector('.surveys-question-drag');
            if (!handle) return;

            handle.setAttribute('draggable', 'true');

            handle.addEventListener('dragstart', (e) => {
                dragged = card;
                card.classList.add('is-dragging');
                if (e.dataTransfer) e.dataTransfer.effectAllowed = 'move';
            });

            handle.addEventListener('dragend', () => {
                card.classList.remove('is-dragging');
                dragged = null;
                document.querySelectorAll('.surveys-question-card.drag-over').forEach((el) => el.classList.remove('drag-over'));
            });

            card.addEventListener('dragover', (e) => {
                e.preventDefault();
                if (dragged && dragged !== card) card.classList.add('drag-over');
            });
            card.addEventListener('dragleave', () => card.classList.remove('drag-over'));
            card.addEventListener('drop', (e) => {
                e.preventDefault();
                card.classList.remove('drag-over');
                if (!dragged || dragged === card) return;
                reorderQuestions(dragged, card);
            });
        });
    }

    function reorderQuestions(fromCard, toCard) {
        const fromPageId = Number(fromCard.dataset.pageId);
        const toPageId = Number(toCard.dataset.pageId);
        const fromQId = Number(fromCard.dataset.questionId);
        const toQId = Number(toCard.dataset.questionId);
        const fromPage = structure.pages.find((p) => p.id === fromPageId);
        const toPage = structure.pages.find((p) => p.id === toPageId);
        if (!fromPage || !toPage) return;
        const fromIdx = fromPage.questions.findIndex((q) => q.id === fromQId);
        if (fromIdx < 0) return;
        const [moved] = fromPage.questions.splice(fromIdx, 1);
        const toIdx = toPage.questions.findIndex((q) => q.id === toQId);
        toPage.questions.splice(toIdx < 0 ? toPage.questions.length : toIdx, 0, moved);
        fromPage.questions.forEach((q, i) => { q.question_order = i; });
        toPage.questions.forEach((q, i) => { q.question_order = i; });
        renderPages();
        scheduleSave();
    }

    function scheduleSave() {
        if (isSyncingFromServer) return;
        if (els.saveStatus) els.saveStatus.textContent = t('save_saving', '');
        clearTimeout(saveTimer);
        saveTimer = setTimeout(saveStructure, 750);
    }

    function reconcileStructureInPlace(server) {
        if (!server || typeof server !== 'object') return;
        const pageIdMap = new Map();
        const questionIdMap = new Map();

        if (server.is_active !== undefined) structure.is_active = Boolean(server.is_active);
        if (server.is_anonymous !== undefined) structure.is_anonymous = Boolean(server.is_anonymous);
        if (server.has_submitted_responses !== undefined) {
            structure.has_submitted_responses = Boolean(server.has_submitted_responses);
            root.dataset.hasSubmitted = structure.has_submitted_responses ? '1' : '0';
        }
        if (server.is_publicly_fillable !== undefined) structure.is_publicly_fillable = Boolean(server.is_publicly_fillable);
        if (server.public_token !== undefined) structure.public_token = server.public_token;
        if (server.public_url !== undefined) structure.public_url = server.public_url;
        if (server.layout_mode !== undefined) structure.layout_mode = server.layout_mode;

        const serverPages = Array.isArray(server.pages) ? server.pages : [];
        const localPages = Array.isArray(structure.pages) ? structure.pages : [];
        const usedServerPageIds = new Set();

        localPages.forEach((localPage) => {
            if (localPage.id > 0) {
                const match = serverPages.find((sp) => sp.id === localPage.id);
                if (match) usedServerPageIds.add(match.id);
            }
        });

        localPages.forEach((localPage, pIdx) => {
            let srvPage = localPage.id > 0
                ? serverPages.find((sp) => sp.id === localPage.id)
                : null;
            if (!srvPage && serverPages[pIdx] && !usedServerPageIds.has(serverPages[pIdx].id)) {
                srvPage = serverPages[pIdx];
                usedServerPageIds.add(srvPage.id);
            }
            if (!srvPage) return;

            const oldPid = localPage.id;
            const newPid = srvPage.id;
            if (newPid && oldPid !== newPid) {
                pageIdMap.set(oldPid, newPid);
                localPage.id = newPid;
                if (els.pages) {
                    const pageEl = els.pages.querySelector(`.surveys-page-card[data-page-id="${oldPid}"]`);
                    if (pageEl) {
                        pageEl.dataset.pageId = String(newPid);
                        const titleInp = pageEl.querySelector(`[data-page-title-id="${oldPid}"]`);
                        if (titleInp) titleInp.dataset.pageTitleId = String(newPid);
                        const descInp = pageEl.querySelector(`[data-page-desc-id="${oldPid}"]`);
                        if (descInp) descInp.dataset.pageDescId = String(newPid);
                        pageEl.querySelectorAll('.surveys-question-card').forEach((card) => {
                            card.dataset.pageId = String(newPid);
                        });
                    }
                }
            }

            const srvQuestions = Array.isArray(srvPage.questions) ? srvPage.questions : [];
            const localQuestions = Array.isArray(localPage.questions) ? localPage.questions : [];
            const usedSrvQIds = new Set();

            localQuestions.forEach((lq) => {
                if (lq.id > 0) {
                    const match = srvQuestions.find((sq) => sq.id === lq.id);
                    if (match) usedSrvQIds.add(match.id);
                }
            });

            localQuestions.forEach((lq, qIdx) => {
                let srvQ = lq.id > 0
                    ? srvQuestions.find((sq) => sq.id === lq.id)
                    : null;
                if (!srvQ && srvQuestions[qIdx] && !usedSrvQIds.has(srvQuestions[qIdx].id)) {
                    srvQ = srvQuestions[qIdx];
                    usedSrvQIds.add(srvQ.id);
                }
                if (!srvQ) return;

                const oldQid = lq.id;
                const newQid = srvQ.id;
                if (newQid && oldQid !== newQid) {
                    questionIdMap.set(oldQid, newQid);
                    lq.id = newQid;
                    if (els.pages) {
                        const card = els.pages.querySelector(`.surveys-question-card[data-question-id="${oldQid}"]`);
                        if (card) {
                            card.dataset.questionId = String(newQid);
                            card.dataset.pageId = String(localPage.id);
                        }
                    }
                }
            });
        });

        const serverRules = Array.isArray(server.logic_rules) ? server.logic_rules : [];
        (structure.logic_rules || []).forEach((rule, rIdx) => {
            if (questionIdMap.has(rule.source_question_id)) {
                rule.source_question_id = questionIdMap.get(rule.source_question_id);
            }
            if (rule.target_question_id != null && questionIdMap.has(rule.target_question_id)) {
                rule.target_question_id = questionIdMap.get(rule.target_question_id);
            }
            if (rule.target_page_id != null && pageIdMap.has(rule.target_page_id)) {
                rule.target_page_id = pageIdMap.get(rule.target_page_id);
            }
            if ((rule.id == null || rule.id < 0) && serverRules[rIdx] && serverRules[rIdx].id > 0) {
                rule.id = serverRules[rIdx].id;
            }
        });

        if (server.settings && typeof server.settings === 'object') {
            structure.settings = {
                ...(structure.settings || {}),
                is_anonymous: Boolean(server.settings.is_anonymous),
            };
            syncPageUiToSettings();
        }
    }

    function saveStructure() {
        const rawTitle = (els.title?.value || '').trim();
        if (!rawTitle) {
            if (els.saveStatus) els.saveStatus.textContent = t('save_error', '');
            return;
        }
        structure.title = rawTitle;
        if (els.toolbarTitle) {
            els.toolbarTitle.textContent = rawTitle;
            els.toolbarTitle.title = rawTitle;
        }
        structure.description = els.desc?.value || '';
        syncStructureFromSettings();
        syncPageUiToSettings();

        fetch(root.dataset.structureUrl, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(structure),
        })
            .then((r) => r.json().then((data) => ({ status: r.status, data })))
            .then(({ status, data }) => {
                if (data.ok && data.structure) {
                    reconcileStructureInPlace(data.structure);
                    syncSettingsFromStructure();
                    const logicRulesEl = document.getElementById('surveyLogicRules');
                    const typingInsideLogic = logicRulesEl && logicRulesEl.contains(document.activeElement);
                    if (!typingInsideLogic) {
                        renderLogicRules();
                    }
                    if (els.saveStatus) els.saveStatus.textContent = t('save_saved', '');
                    setTimeout(() => {
                        if (els.saveStatus && els.saveStatus.textContent === t('save_saved', '')) {
                            els.saveStatus.textContent = '';
                        }
                    }, 2200);
                } else if (els.saveStatus) {
                    els.saveStatus.textContent = status === 409 && data.error === 'anonymity_locked'
                        ? t('anonymity_locked', '')
                        : (data.error || t('save_error', ''));
                }
            })
            .catch(() => {
                if (els.saveStatus) els.saveStatus.textContent = t('save_error', '');
            });
    }

    function bindMobileTabs() {
        const tabs = document.querySelectorAll('.surveys-mobile-tab[data-editor-tab]');
        tabs.forEach((btn) => {
            btn.addEventListener('click', () => {
                const tab = btn.getAttribute('data-editor-tab');
                root.setAttribute('data-active-tab', tab);
                tabs.forEach((other) => {
                    const active = other === btn;
                    other.classList.toggle('is-active', active);
                    other.setAttribute('aria-pressed', active ? 'true' : 'false');
                });
                const logicSection = document.getElementById('surveyLogicSection');
                if (tab === 'logic' && logicSection) {
                    logicSection.open = true;
                }
            });
        });
    }

    function bindClipboardBtn(btn, input) {
        if (!btn || !input) return;
        btn.addEventListener('click', () => {
            if (!input.value) return;
            navigator.clipboard.writeText(input.value).then(() => {
                btn.innerHTML = '<i class="bi bi-check-lg" aria-hidden="true"></i>';
                setTimeout(() => {
                    btn.innerHTML = '<i class="bi bi-clipboard" aria-hidden="true"></i>';
                }, 1500);
            });
        });
    }

    function bindSettings() {
        [
            els.title,
            els.desc,
            els.layoutMode,
            els.isAnonymous,
            els.onePerUser,
            els.requireEmail,
            els.onePerEmail,
            els.allowEdit,
            els.startsAt,
            els.endsAt,
            els.progressBar,
            els.shuffle,
            els.confirmMsg,
            els.anotherLink,
            els.disableAutosave,
        ].forEach((el) => {
            if (!el) return;
            el.addEventListener('input', () => {
                if (el === els.title && els.toolbarTitle) {
                    els.toolbarTitle.textContent = els.title.value || structure.title;
                }
                scheduleSave();
            });
            el.addEventListener('change', scheduleSave);
        });

        if (els.isActive) {
            els.isActive.addEventListener('change', () => {
                const desired = Boolean(els.isActive.checked);
                structure.is_active = desired;
                const toggleActiveUrl = root.dataset.toggleActiveUrl;
                if (toggleActiveUrl) {
                    fetch(toggleActiveUrl, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ is_active: desired }),
                    })
                        .then((r) => r.json())
                        .then((data) => {
                            if (data.ok) {
                                structure.is_active = Boolean(data.is_active);
                                els.isActive.checked = structure.is_active;
                            } else {
                                els.isActive.checked = !desired;
                            }
                        })
                        .catch(() => {
                            scheduleSave();
                        });
                } else {
                    scheduleSave();
                }
            });
        }

        if (els.themeColorEnabled) {
            els.themeColorEnabled.addEventListener('change', () => {
                const enabled = Boolean(els.themeColorEnabled.checked);
                if (els.themeColorRow) els.themeColorRow.classList.toggle('d-none', !enabled);
                if (enabled && els.themeColor) {
                    window.ModColorPicker?.initAll(els.themeColorRow || document);
                }
                scheduleSave();
            });
        }

        if (els.themeColor) {
            els.themeColor.addEventListener('input', () => {
                if (els.themeColorEnabled && !els.themeColorEnabled.checked) {
                    els.themeColorEnabled.checked = true;
                    els.themeColorRow?.classList.remove('d-none');
                }
                scheduleSave();
            });
            els.themeColor.addEventListener('change', scheduleSave);
        }

        if (els.themeColorReset) {
            els.themeColorReset.addEventListener('click', () => {
                syncThemeColorUI('');
                scheduleSave();
            });
        }

        if (els.addPage) els.addPage.addEventListener('click', addPage);

        const shareModalFill = document.getElementById('shareModalPublicFill');

        function setPublicFillUI(active) {
            if (els.publicFill) els.publicFill.checked = active;
            if (shareModalFill) shareModalFill.checked = active;
            if (els.publicLinkGroup) els.publicLinkGroup.classList.toggle('d-none', !active);
            const shareGroup = document.getElementById('shareModalLinkGroup');
            if (shareGroup) shareGroup.classList.toggle('d-none', !active);
        }

        function togglePublicFill(desiredActive) {
            fetch(root.dataset.togglePublicUrl, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ enabled: desiredActive }),
            })
                .then((r) => r.json())
                .then((data) => {
                    if (!data.ok) {
                        setPublicFillUI(!desiredActive);
                        return;
                    }
                    const active = !!data.is_publicly_fillable;
                    setPublicFillUI(active);
                    if (els.publicLink) els.publicLink.value = data.public_url || '';
                    const shareInput = document.getElementById('shareModalLinkInput');
                    if (shareInput) shareInput.value = data.public_url || '';
                })
                .catch(() => setPublicFillUI(!desiredActive));
        }

        if (els.publicFill) {
            els.publicFill.addEventListener('change', () => togglePublicFill(els.publicFill.checked));
        }
        if (shareModalFill) {
            shareModalFill.addEventListener('change', () => togglePublicFill(shareModalFill.checked));
        }

        bindClipboardBtn(els.copyLink, els.publicLink);
        bindClipboardBtn(document.getElementById('shareModalCopyBtn'), document.getElementById('shareModalLinkInput'));
        bindClipboardBtn(document.getElementById('shareModalInternalCopyBtn'), document.getElementById('shareModalInternalInput'));

        const shareBtn = document.getElementById('surveyShareBtn');
        const shareModalEl = document.getElementById('surveyShareModal');
        if (shareBtn && shareModalEl && window.bootstrap && window.bootstrap.Modal) {
            shareBtn.addEventListener('click', () => {
                window.bootstrap.Modal.getOrCreateInstance(shareModalEl).show();
            });
        }

        if (els.headerInput) {
            els.headerInput.addEventListener('change', () => {
                const file = els.headerInput.files[0];
                if (!file) return;
                const fd = new FormData();
                fd.append('header_image', file);
                fetch(root.dataset.headerUrl, { method: 'POST', body: fd })
                    .then((r) => r.json())
                    .then((data) => {
                        if (data.ok) {
                            const preview = document.getElementById('surveyHeaderPreview');
                            if (preview) {
                                const img = document.createElement('img');
                                img.src = data.url + '?t=' + Date.now();
                                img.className = 'surveys-header-image';
                                img.id = 'surveyHeaderPreview';
                                img.alt = '';
                                preview.replaceWith(img);
                            }
                        }
                    });
            });
        }

        renderLogicRules();
        const addLogicBtn = document.getElementById('surveyAddLogicBtn');
        if (addLogicBtn) {
            addLogicBtn.addEventListener('click', () => {
                structure.logic_rules = structure.logic_rules || [];
                const questions = allQuestions();
                if (!questions.length) return;
                const firstQ = questions[0];
                structure.logic_rules.push({
                    id: tempId(),
                    source_question_id: firstQ.id,
                    operator: 'equals',
                    value: defaultLogicValueForQuestion(firstQ),
                    action: 'hide_question',
                    target_page_id: null,
                    target_question_id: questions[1]?.id || firstQ.id,
                    rule_order: structure.logic_rules.length,
                });
                editingLogicIdx = structure.logic_rules.length - 1;
                renderLogicRules();
                scheduleSave();
            });
        }
    }

    function allQuestions() {
        const list = [];
        (structure.pages || []).forEach((p) => (p.questions || []).forEach((q) => list.push({ ...q, page_id: p.id })));
        return list;
    }

    function escapeHtml(text) {
        return String(text ?? '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }

    function sameId(a, b) {
        return Number(a) === Number(b);
    }

    function findQuestionById(id) {
        return allQuestions().find((q) => sameId(q.id, id)) || null;
    }

    function questionDisplayLabel(q) {
        const label = (q?.label || '').trim();
        return label || t('question_default_name', 'Frage');
    }

    function pageDisplayLabel(page) {
        const title = (page?.title || '').trim();
        return title || t('page_default_name', 'Seite');
    }

    function isPageAction(action) {
        return action === 'goto_page' || action === 'skip_page';
    }

    function isQuestionAction(action) {
        return action === 'hide_question' || action === 'show_question';
    }

    function operatorsForQuestion(q) {
        const type = q?.question_type;
        if (type === 'rating_stars' || type === 'number' || type === 'slider') {
            return [
                ['equals', LOGIC_I18N.op_equals || '='],
                ['not_equals', LOGIC_I18N.op_not_equals || '≠'],
                ['greater_than', '>'],
                ['less_than', '<'],
                ['is_empty', LOGIC_I18N.op_empty || ''],
                ['is_not_empty', LOGIC_I18N.op_not_empty || ''],
            ];
        }
        if (isChoiceType(type)) {
            return [
                ['equals', LOGIC_I18N.op_equals || '='],
                ['not_equals', LOGIC_I18N.op_not_equals || '≠'],
                ['is_empty', LOGIC_I18N.op_empty || ''],
                ['is_not_empty', LOGIC_I18N.op_not_empty || ''],
            ];
        }
        return [
            ['equals', LOGIC_I18N.op_equals || '='],
            ['not_equals', LOGIC_I18N.op_not_equals || '≠'],
            ['contains', LOGIC_I18N.op_contains || ''],
            ['is_empty', LOGIC_I18N.op_empty || ''],
            ['is_not_empty', LOGIC_I18N.op_not_empty || ''],
        ];
    }

    function operatorNeedsValue(operator) {
        return operator !== 'is_empty' && operator !== 'is_not_empty';
    }

    function choiceOptions(q) {
        return (q?.config?.options || []).filter((opt) => opt && (opt.id != null || opt.label));
    }

    function defaultLogicValueForQuestion(q) {
        if (!q) return '';
        if (isChoiceType(q.question_type)) {
            const opts = choiceOptions(q);
            if (!opts.length) return '';
            return opts[0].id != null ? String(opts[0].id) : String(opts[0].label);
        }
        if (q.question_type === 'rating_stars') return String(Number(q.config?.max_stars) || 5);
        if (q.question_type === 'number' || q.question_type === 'slider') return '0';
        return '';
    }

    function normalizeLogicValueForQuestion(rule, q) {
        if (!operatorNeedsValue(rule.operator)) {
            rule.value = null;
            return;
        }
        if (isChoiceType(q?.question_type)) {
            const opts = choiceOptions(q);
            const match = opts.find((opt) => String(opt.id) === String(rule.value) || String(opt.label) === String(rule.value));
            rule.value = match ? (match.id != null ? String(match.id) : String(match.label)) : defaultLogicValueForQuestion(q);
            return;
        }
        if (q?.question_type === 'rating_stars') {
            const max = Number(q.config?.max_stars) || 5;
            const num = Number(rule.value);
            rule.value = (!Number.isFinite(num) || num < 1 || num > max) ? String(max) : String(num);
            return;
        }
        if ((q?.question_type === 'number' || q?.question_type === 'slider') && (rule.value === '' || rule.value == null)) {
            rule.value = defaultLogicValueForQuestion(q);
        }
    }

    function ensureValidOperator(rule, q) {
        const allowed = operatorsForQuestion(q).map((pair) => pair[0]);
        if (!allowed.includes(rule.operator)) {
            rule.operator = 'equals';
        }
    }

    function formatRuleValueLabel(rule, sourceQ) {
        if (!operatorNeedsValue(rule.operator)) return '';
        const val = rule.value;
        if (val == null || val === '') return '…';
        if (isChoiceType(sourceQ?.question_type)) {
            const opt = choiceOptions(sourceQ).find((o) => String(o.id) === String(val) || String(o.label) === String(val));
            return opt ? (opt.label || String(val)) : String(val);
        }
        if (sourceQ?.question_type === 'rating_stars') {
            return `${val} ★`;
        }
        return String(val);
    }

    function actionSummaryLabel(action) {
        const map = {
            goto_page: LOGIC_I18N.action_goto_page || action,
            skip_page: LOGIC_I18N.action_skip_page || action,
            hide_question: LOGIC_I18N.action_hide_question || action,
            show_question: LOGIC_I18N.action_show_question || action,
        };
        return map[action] || action;
    }

    function targetSummaryLabel(rule) {
        if (isPageAction(rule.action)) {
            const page = (structure.pages || []).find((p) => sameId(p.id, rule.target_page_id));
            return pageDisplayLabel(page);
        }
        return questionDisplayLabel(findQuestionById(rule.target_question_id));
    }

    function summarizeLogicRule(rule) {
        const src = findQuestionById(rule.source_question_id);
        const srcLabel = questionDisplayLabel(src);
        const opMap = {
            equals: LOGIC_I18N.op_equals || '=',
            not_equals: LOGIC_I18N.op_not_equals || '≠',
            contains: LOGIC_I18N.op_contains || 'contains',
            greater_than: '>',
            less_than: '<',
            is_empty: LOGIC_I18N.op_empty || 'empty',
            is_not_empty: LOGIC_I18N.op_not_empty || 'not empty',
        };
        const op = opMap[rule.operator] || rule.operator;
        const action = actionSummaryLabel(rule.action);
        const target = targetSummaryLabel(rule);
        if (!operatorNeedsValue(rule.operator)) {
            return fmt(LOGIC_I18N.summary_empty_tpl || '{source} {op} → {action} {target}', {
                source: srcLabel,
                op,
                action,
                target,
            });
        }
        return fmt(LOGIC_I18N.summary_tpl || '{source} {op} {value} → {action} {target}', {
            source: srcLabel,
            op,
            value: formatRuleValueLabel(rule, src),
            action,
            target,
        });
    }

    function buildValueFieldHtml(rule, sourceQ) {
        if (!operatorNeedsValue(rule.operator)) {
            return '<div class="logic-val-wrap d-none"></div>';
        }
        const type = sourceQ?.question_type;
        if (isChoiceType(type)) {
            const opts = choiceOptions(sourceQ);
            if (!opts.length) {
                return `<div class="text-muted small mb-1 logic-val-wrap">${escapeHtml(LOGIC_I18N.no_options || '')}</div>`;
            }
            const optionsHtml = opts.map((opt) => {
                const val = opt.id != null ? String(opt.id) : String(opt.label);
                const selected = String(rule.value) === val ? 'selected' : '';
                return `<option value="${escapeHtml(val)}" ${selected}>${escapeHtml(opt.label || val)}</option>`;
            }).join('');
            return `<select class="form-select form-select-sm mb-1 logic-val" data-mod-pill-select>${optionsHtml}</select>`;
        }
        if (type === 'rating_stars') {
            const max = Number(sourceQ.config?.max_stars) || 5;
            const optionsHtml = Array.from({ length: max }, (_, i) => {
                const n = String(i + 1);
                const selected = String(rule.value) === n ? 'selected' : '';
                return `<option value="${n}" ${selected}>${n} ★</option>`;
            }).join('');
            return `<select class="form-select form-select-sm mb-1 logic-val" data-mod-pill-select>${optionsHtml}</select>`;
        }
        if (type === 'number' || type === 'slider') {
            return `<input type="number" class="form-control form-control-sm mod-pill-input mb-1 logic-val" value="${escapeHtml(rule.value ?? '')}" placeholder="${escapeHtml(LOGIC_I18N.value_placeholder || '')}" step="any">`;
        }
        return `<input type="text" class="form-control form-control-sm mod-pill-input mb-1 logic-val" value="${escapeHtml(rule.value ?? '')}" placeholder="${escapeHtml(LOGIC_I18N.value_placeholder || '')}">`;
    }

    function buildTargetFieldHtml(rule, questions) {
        if (isQuestionAction(rule.action)) {
            const qOpts = questions.map((q) => {
                const selected = sameId(q.id, rule.target_question_id) ? 'selected' : '';
                return `<option value="${q.id}" ${selected}>${escapeHtml(questionDisplayLabel(q))}</option>`;
            }).join('');
            return `
                <label class="form-label small mb-0 text-muted">${escapeHtml(LOGIC_I18N.target_question || '')}</label>
                <select class="form-select form-select-sm mb-1 logic-target" data-mod-pill-select>${qOpts}</select>
            `;
        }
        const pageOpts = (structure.pages || []).map((p) => {
            const selected = sameId(p.id, rule.target_page_id) ? 'selected' : '';
            return `<option value="${p.id}" ${selected}>${escapeHtml(pageDisplayLabel(p))}</option>`;
        }).join('');
        return `
            <label class="form-label small mb-0 text-muted">${escapeHtml(LOGIC_I18N.target_page || '')}</label>
            <select class="form-select form-select-sm mb-1 logic-target" data-mod-pill-select>${pageOpts}</select>
        `;
    }

    function syncRuleTargets(rule) {
        const questions = allQuestions();
        if (isQuestionAction(rule.action)) {
            rule.target_page_id = null;
            if (!findQuestionById(rule.target_question_id)) {
                const fallback = questions.find((q) => !sameId(q.id, rule.source_question_id)) || questions[0];
                rule.target_question_id = fallback ? fallback.id : null;
            }
        } else {
            rule.target_question_id = null;
            if (!(structure.pages || []).some((p) => sameId(p.id, rule.target_page_id))) {
                rule.target_page_id = structure.pages?.[0]?.id ?? null;
            }
        }
    }

    function getLogicRule(idx) {
        return (structure.logic_rules || [])[idx] || null;
    }

    function renderLogicRules() {
        const container = document.getElementById('surveyLogicRules');
        if (!container) return;
        container.innerHTML = '';
        structure.logic_rules = structure.logic_rules || [];
        if (editingLogicIdx != null && (editingLogicIdx < 0 || editingLogicIdx >= structure.logic_rules.length)) {
            editingLogicIdx = null;
        }

        if (!structure.logic_rules.length) {
            const empty = document.createElement('p');
            empty.className = 'text-muted small mb-0';
            empty.textContent = LOGIC_I18N.empty || '';
            container.appendChild(empty);
            return;
        }

        structure.logic_rules.forEach((rule, idx) => {
            const questions = allQuestions();
            const sourceQ = findQuestionById(rule.source_question_id) || questions[0];
            if (sourceQ && !sameId(rule.source_question_id, sourceQ.id)) {
                rule.source_question_id = sourceQ.id;
            }
            ensureValidOperator(rule, sourceQ);
            normalizeLogicValueForQuestion(rule, sourceQ);
            syncRuleTargets(rule);

            const row = document.createElement('div');
            row.className = `surveys-logic-rule ${editingLogicIdx === idx ? 'surveys-logic-rule--editing' : 'surveys-logic-rule--summary'}`;

            if (editingLogicIdx !== idx) {
                row.innerHTML = `
                    <button type="button" class="surveys-logic-summary logic-edit" title="${escapeHtml(LOGIC_I18N.edit_rule || '')}">
                        <span class="surveys-logic-summary-text">${escapeHtml(summarizeLogicRule(rule))}</span>
                        <i class="bi bi-pencil surveys-logic-summary-icon" aria-hidden="true"></i>
                    </button>
                    <button type="button" class="btn btn-sm btn-link text-danger p-0 logic-del" title="${escapeHtml(LOGIC_I18N.remove_rule || '')}" aria-label="${escapeHtml(LOGIC_I18N.remove_rule || '')}">
                        <i class="bi bi-trash" aria-hidden="true"></i>
                    </button>
                `;
                row.querySelector('.logic-edit').addEventListener('click', () => {
                    editingLogicIdx = idx;
                    renderLogicRules();
                });
                row.querySelector('.logic-del').addEventListener('click', () => {
                    structure.logic_rules.splice(idx, 1);
                    if (editingLogicIdx === idx) editingLogicIdx = null;
                    else if (editingLogicIdx != null && editingLogicIdx > idx) editingLogicIdx -= 1;
                    renderLogicRules();
                    scheduleSave();
                });
                container.appendChild(row);
                return;
            }

            const qOpts = questions.map((q) => {
                const selected = sameId(q.id, rule.source_question_id) ? 'selected' : '';
                return `<option value="${q.id}" ${selected}>${escapeHtml(questionDisplayLabel(q))}</option>`;
            }).join('');
            const opOpts = operatorsForQuestion(sourceQ).map(([value, label]) => {
                const selected = rule.operator === value ? 'selected' : '';
                return `<option value="${value}" ${selected}>${escapeHtml(label)}</option>`;
            }).join('');

            row.innerHTML = `
                <div class="d-flex justify-content-between align-items-center mb-2">
                    <div class="fw-semibold small">${escapeHtml(fmt(LOGIC_I18N.rule_title || 'Rule {num}', { num: idx + 1 }))}</div>
                    <button type="button" class="btn btn-sm btn-link p-0 logic-done">${escapeHtml(LOGIC_I18N.done || '')}</button>
                </div>
                <label class="form-label small mb-0 text-muted">${escapeHtml(LOGIC_I18N.when_question || '')}</label>
                <select class="form-select form-select-sm mb-1 logic-src" data-mod-pill-select>${qOpts}</select>
                <label class="form-label small mb-0 text-muted">${escapeHtml(LOGIC_I18N.condition || '')}</label>
                <select class="form-select form-select-sm mb-1 logic-op" data-mod-pill-select>${opOpts}</select>
                ${buildValueFieldHtml(rule, sourceQ)}
                <label class="form-label small mb-0 text-muted">${escapeHtml(LOGIC_I18N.then || '')}</label>
                <select class="form-select form-select-sm mb-1 logic-action" data-mod-pill-select>
                    <option value="hide_question" ${rule.action === 'hide_question' ? 'selected' : ''}>${escapeHtml(LOGIC_I18N.action_hide_question || '')}</option>
                    <option value="show_question" ${rule.action === 'show_question' ? 'selected' : ''}>${escapeHtml(LOGIC_I18N.action_show_question || '')}</option>
                    <option value="goto_page" ${rule.action === 'goto_page' ? 'selected' : ''}>${escapeHtml(LOGIC_I18N.action_goto_page || '')}</option>
                    <option value="skip_page" ${rule.action === 'skip_page' ? 'selected' : ''}>${escapeHtml(LOGIC_I18N.action_skip_page || '')}</option>
                </select>
                ${buildTargetFieldHtml(rule, questions)}
                <button type="button" class="btn btn-sm btn-link text-danger p-0 logic-del">${escapeHtml(LOGIC_I18N.remove_rule || '')}</button>
            `;

            const refreshEditor = () => {
                editingLogicIdx = idx;
                renderLogicRules();
                scheduleSave();
            };

            row.querySelector('.logic-src').addEventListener('change', (e) => {
                const current = getLogicRule(idx);
                if (!current) return;
                current.source_question_id = Number(e.target.value);
                const nextQ = findQuestionById(current.source_question_id);
                ensureValidOperator(current, nextQ);
                current.value = defaultLogicValueForQuestion(nextQ);
                syncRuleTargets(current);
                refreshEditor();
            });
            row.querySelector('.logic-op').addEventListener('change', (e) => {
                const current = getLogicRule(idx);
                if (!current) return;
                current.operator = e.target.value;
                normalizeLogicValueForQuestion(current, findQuestionById(current.source_question_id));
                refreshEditor();
            });
            const valEl = row.querySelector('.logic-val');
            if (valEl) {
                valEl.addEventListener('change', (e) => {
                    const current = getLogicRule(idx);
                    if (!current) return;
                    current.value = e.target.value;
                    scheduleSave();
                });
            }
            row.querySelector('.logic-action').addEventListener('change', (e) => {
                const current = getLogicRule(idx);
                if (!current) return;
                current.action = e.target.value;
                syncRuleTargets(current);
                refreshEditor();
            });
            row.querySelector('.logic-target').addEventListener('change', (e) => {
                const current = getLogicRule(idx);
                if (!current) return;
                const value = Number(e.target.value);
                if (isQuestionAction(current.action)) {
                    current.target_question_id = value;
                    current.target_page_id = null;
                } else {
                    current.target_page_id = value;
                    current.target_question_id = null;
                }
                scheduleSave();
            });
            row.querySelector('.logic-done').addEventListener('click', () => {
                editingLogicIdx = null;
                renderLogicRules();
            });
            row.querySelector('.logic-del').addEventListener('click', () => {
                structure.logic_rules.splice(idx, 1);
                editingLogicIdx = null;
                renderLogicRules();
                scheduleSave();
            });
            container.appendChild(row);
        });

        window.InventoryPillSelect?.enhanceAll(container);
    }

    if (!structure.pages || !structure.pages.length) {
        structure.pages = [{
            id: tempId(),
            title: fmt(t('page_label', 'Seite {num}'), { num: 1 }),
            page_order: 0,
            questions: [],
            show_title: false,
            show_description: false,
        }];
    }

    const panel = document.getElementById('surveySettingsPanel');
    if (panel) {
        if (typeof window.mountPillDateTimeInput === 'function') {
            if (els.startsAt) {
                startsAtApi = window.mountPillDateTimeInput(els.startsAt, { i18n: WHEEL_I18N, defaultUseTime: true });
            }
            if (els.endsAt) {
                endsAtApi = window.mountPillDateTimeInput(els.endsAt, { i18n: WHEEL_I18N, defaultUseTime: true });
            }
        }
        enhancePortalWidgets(panel);
    }

    syncSettingsFromStructure();
    syncPageUiFromSettings();
    renderPages();
    bindMobileTabs();
    bindSettings();
})();
