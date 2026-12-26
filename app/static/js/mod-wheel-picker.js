/**
 * Portal-wide Wheel Date/Time Picker & Pill DateTime Input
 * Extracted from Kanban Board wheel picker for reuse across all modules.
 */
(function (global) {
    'use strict';

    function escapeHtml(str) {
        return String(str == null ? '' : str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function pad(n) {
        return String(n).padStart(2, '0');
    }

    function formatDisplayValue(raw) {
        const s = raw ? String(raw).trim() : '';
        if (!s) return '';
        const dtMatch = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(s);
        if (dtMatch) {
            return `${dtMatch[3]}.${dtMatch[2]}.${dtMatch[1]} · ${dtMatch[4]}:${dtMatch[5]}`;
        }
        const dateOnly = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
        if (dateOnly) {
            return `${dateOnly[3]}.${dateOnly[2]}.${dateOnly[1]}`;
        }
        const timeOnly = /^(\d{1,2}):(\d{2})/.exec(s);
        if (timeOnly) {
            return `${pad(Number(timeOnly[1]))}:${timeOnly[2]}`;
        }
        return s;
    }

    function createWheelDateTimePicker(rootEl, opts = {}) {
        if (!rootEl) return null;
        const ITEM_H = 36;
        const timeOnly = Boolean(opts.timeOnly);
        const dateOnlyMode = !timeOnly && Boolean(opts.dateOnly);
        const labels = opts.i18n || {};
        const monthNames = Array.isArray(opts.monthNames) && opts.monthNames.length === 12
            ? opts.monthNames
            : ['Jan', 'Feb', 'Mär', 'Apr', 'Mai', 'Jun', 'Jul', 'Aug', 'Sep', 'Okt', 'Nov', 'Dez'];
        const now = new Date();
        const minYear = opts.minYear !== undefined && !Number.isNaN(Number(opts.minYear))
            ? Number(opts.minYear)
            : 1900;
        const maxYear = opts.maxYear !== undefined && !Number.isNaN(Number(opts.maxYear))
            ? Number(opts.maxYear)
            : Math.max(now.getFullYear() + 300, 2300);

        const state = {
            year: now.getFullYear(),
            month: now.getMonth() + 1,
            day: now.getDate(),
            hour: now.getHours(),
            minute: now.getMinutes(),
            useTime: timeOnly || (!dateOnlyMode && Boolean(opts.defaultUseTime)),
        };

        const withTimeLabel = labels.withTime || 'Uhrzeit';
        const todayLabel = labels.today || 'Heute';
        const deleteLabel = labels.delete || 'Löschen';
        const applyLabel = labels.customFieldDone || labels.apply || 'Übernehmen';

        rootEl.innerHTML = `
            <div class="mod-wheel-picker">
                <div class="mod-wheel-picker__head">
                    <span class="mod-wheel-picker__preview" data-wheel-preview></span>
                    ${(timeOnly || dateOnlyMode) ? '' : `
                    <label class="mod-wheel-time-toggle">
                        <input type="checkbox" class="form-check-input" data-wheel-time-check>
                        <span>${escapeHtml(withTimeLabel)}</span>
                    </label>`}
                </div>
                <div class="mod-wheel-picker__stage">
                    <div class="mod-wheel-picker__highlight" aria-hidden="true"></div>
                    <div class="mod-wheel-col" data-wheel-col="day" aria-label="${escapeHtml(labels.day || 'Tag')}" ${timeOnly ? 'hidden' : ''}></div>
                    <div class="mod-wheel-col mod-wheel-col--month" data-wheel-col="month" aria-label="${escapeHtml(labels.month || 'Monat')}" ${timeOnly ? 'hidden' : ''}></div>
                    <div class="mod-wheel-col mod-wheel-col--year" data-wheel-col="year" aria-label="${escapeHtml(labels.year || 'Jahr')}" ${timeOnly ? 'hidden' : ''}></div>
                    <div class="mod-wheel-col" data-wheel-col="hour" aria-label="${escapeHtml(labels.hour || 'Stunde')}" ${timeOnly ? '' : 'hidden'}></div>
                    <span class="mod-wheel-sep" data-wheel-sep ${timeOnly ? '' : 'hidden'}>:</span>
                    <div class="mod-wheel-col" data-wheel-col="minute" aria-label="${escapeHtml(labels.minute || 'Minute')}" ${timeOnly ? '' : 'hidden'}></div>
                </div>
                ${opts.showFooter ? `
                <div class="mod-wheel-picker__footer">
                    <div class="d-flex gap-1">
                        ${timeOnly ? '' : `<button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost" data-wheel-today>${escapeHtml(todayLabel)}</button>`}
                        <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--ghost text-danger" data-wheel-clear>${escapeHtml(deleteLabel)}</button>
                    </div>
                    <button type="button" class="btn btn-sm btn-accent mod-pill-btn" data-wheel-apply>${escapeHtml(applyLabel)}</button>
                </div>` : ''}
            </div>
        `;

        const previewEl = rootEl.querySelector('[data-wheel-preview]');
        const timeCheck = rootEl.querySelector('[data-wheel-time-check]');
        const sepEl = rootEl.querySelector('[data-wheel-sep]');
        const cols = {
            day: rootEl.querySelector('[data-wheel-col="day"]'),
            month: rootEl.querySelector('[data-wheel-col="month"]'),
            year: rootEl.querySelector('[data-wheel-col="year"]'),
            hour: rootEl.querySelector('[data-wheel-col="hour"]'),
            minute: rootEl.querySelector('[data-wheel-col="minute"]'),
        };

        const colMeta = {
            day: { items: [], loop: true },
            month: { items: [], loop: true },
            year: { items: [], loop: false },
            hour: { items: [], loop: true },
            minute: { items: [], loop: true },
        };
        const LOOP_COPIES = 5;
        const MID_COPY = 2;

        function daysInMonth(y, m) {
            return new Date(y, m, 0).getDate();
        }

        function getValue() {
            if (timeOnly) return `${pad(state.hour)}:${pad(state.minute)}`;
            const dateStr = `${state.year}-${pad(state.month)}-${pad(state.day)}`;
            return state.useTime ? `${dateStr}T${pad(state.hour)}:${pad(state.minute)}` : dateStr;
        }

        function updatePreview() {
            if (!previewEl) return;
            if (timeOnly) {
                previewEl.textContent = `${pad(state.hour)}:${pad(state.minute)}`;
                return;
            }
            const base = `${pad(state.day)}.${pad(state.month)}.${state.year}`;
            previewEl.textContent = state.useTime ? `${base} · ${pad(state.hour)}:${pad(state.minute)}` : base;
        }

        function emitChange() {
            updatePreview();
            if (typeof opts.onChange === 'function') opts.onChange(getValue());
        }

        function renderCol(name, items, currentVal) {
            const col = cols[name];
            if (!col) return;
            colMeta[name].items = items;
            const copies = colMeta[name].loop ? LOOP_COPIES : 1;
            const htmlParts = [];
            for (let c = 0; c < copies; c++) {
                for (let i = 0; i < items.length; i++) {
                    const it = items[i];
                    htmlParts.push(`<div class="mod-wheel-item${it.value === currentVal ? ' is-selected' : ''}" data-wheel-val="${it.value}">${escapeHtml(it.label)}</div>`);
                }
            }
            col.innerHTML = htmlParts.join('');
        }

        function syncSelectedClass(name, val) {
            const col = cols[name];
            if (!col) return;
            col.querySelectorAll('.mod-wheel-item').forEach((el) => {
                el.classList.toggle('is-selected', Number(el.getAttribute('data-wheel-val')) === val);
            });
        }

        function scrollColToVal(name, val, behavior = 'auto') {
            const col = cols[name];
            const meta = colMeta[name];
            if (!col || !meta.items.length) return;
            const idx = meta.items.findIndex((it) => it.value === val);
            if (idx < 0) return;
            const targetIdx = meta.loop ? (MID_COPY * meta.items.length + idx) : idx;
            col.scrollTo({ top: targetIdx * ITEM_H, behavior });
        }

        function renderDays(behavior = 'auto') {
            const maxD = daysInMonth(state.year, state.month);
            if (state.day > maxD) state.day = maxD;
            const dayItems = [];
            for (let d = 1; d <= maxD; d++) dayItems.push({ value: d, label: pad(d) });
            renderCol('day', dayItems, state.day);
            scrollColToVal('day', state.day, behavior);
        }

        function renderAllCols() {
            const monthItems = monthNames.map((m, i) => ({ value: i + 1, label: m }));
            const yMin = Math.min(minYear, state.year);
            const yMax = Math.max(maxYear, state.year);
            const yearItems = [];
            for (let y = yMin; y <= yMax; y++) yearItems.push({ value: y, label: String(y) });
            const hourItems = [];
            for (let h = 0; h < 24; h++) hourItems.push({ value: h, label: pad(h) });
            const minItems = [];
            for (let m = 0; m < 60; m++) minItems.push({ value: m, label: pad(m) });

            if (!timeOnly) {
                renderDays('auto');
                renderCol('month', monthItems, state.month);
                renderCol('year', yearItems, state.year);
            }
            renderCol('hour', hourItems, state.hour);
            renderCol('minute', minItems, state.minute);
        }

        function syncTimeVisibility() {
            const showTime = timeOnly || state.useTime;
            if (timeCheck) timeCheck.checked = showTime;
            if (cols.hour) cols.hour.hidden = !showTime;
            if (cols.minute) cols.minute.hidden = !showTime;
            if (sepEl) sepEl.hidden = !showTime;
            if (showTime) {
                requestAnimationFrame(() => {
                    scrollColToVal('hour', state.hour, 'auto');
                    scrollColToVal('minute', state.minute, 'auto');
                });
            }
        }

        function snapNow() {
            if (!timeOnly) {
                scrollColToVal('day', state.day, 'auto');
                scrollColToVal('month', state.month, 'auto');
                scrollColToVal('year', state.year, 'auto');
            }
            if (timeOnly || state.useTime) {
                scrollColToVal('hour', state.hour, 'auto');
                scrollColToVal('minute', state.minute, 'auto');
            }
        }

        function setValue(raw, { hasTimeHint } = {}) {
            const s = raw ? String(raw).trim() : '';
            if (timeOnly) {
                const tm = /^(\d{1,2}):(\d{2})/.exec(s);
                if (tm) {
                    state.hour = Math.max(0, Math.min(23, Number(tm[1])));
                    state.minute = Math.max(0, Math.min(59, Number(tm[2])));
                } else {
                    const cur = new Date();
                    state.hour = cur.getHours();
                    state.minute = cur.getMinutes();
                }
                state.useTime = true;
                renderAllCols();
                syncTimeVisibility();
                snapNow();
                updatePreview();
                return;
            }
            let parsed = false;
            let useTime = Boolean(opts.defaultUseTime);
            const dateOnly = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
            const dtMatch = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(s);
            if (dateOnly) {
                state.year = Number(dateOnly[1]);
                state.month = Number(dateOnly[2]);
                state.day = Number(dateOnly[3]);
                state.hour = 0;
                state.minute = 0;
                useTime = false;
                parsed = true;
            } else if (dtMatch) {
                state.year = Number(dtMatch[1]);
                state.month = Number(dtMatch[2]);
                state.day = Number(dtMatch[3]);
                state.hour = Number(dtMatch[4]);
                state.minute = Number(dtMatch[5]);
                useTime = hasTimeHint !== undefined ? Boolean(hasTimeHint) : true;
                parsed = true;
            } else if (s) {
                const d = new Date(s);
                if (!Number.isNaN(d.getTime())) {
                    state.year = d.getFullYear();
                    state.month = d.getMonth() + 1;
                    state.day = d.getDate();
                    state.hour = d.getHours();
                    state.minute = d.getMinutes();
                    useTime = hasTimeHint !== undefined ? Boolean(hasTimeHint) : (state.hour !== 0 || state.minute !== 0);
                    parsed = true;
                }
            }
            if (!parsed) {
                const cur = new Date();
                state.year = cur.getFullYear();
                state.month = cur.getMonth() + 1;
                state.day = cur.getDate();
                state.hour = cur.getHours();
                state.minute = 0;
                useTime = Boolean(opts.defaultUseTime);
            }
            state.useTime = dateOnlyMode ? false : useTime;
            renderAllCols();
            syncTimeVisibility();
            snapNow();
            updatePreview();
        }

        Object.entries(cols).forEach(([name, col]) => {
            if (!col) return;
            let scrollTimer = null;
            col.addEventListener('scroll', () => {
                if (scrollTimer) clearTimeout(scrollTimer);
                scrollTimer = setTimeout(() => {
                    const meta = colMeta[name];
                    const n = meta.items.length;
                    if (!n) return;
                    const total = meta.loop ? n * LOOP_COPIES : n;
                    const rawIdx = Math.max(0, Math.min(total - 1, Math.round(col.scrollTop / ITEM_H)));
                    const logicalIdx = meta.loop ? (((rawIdx % n) + n) % n) : rawIdx;
                    const newVal = meta.items[logicalIdx].value;
                    if (meta.loop) {
                        const centerIdx = MID_COPY * n + logicalIdx;
                        if (rawIdx !== centerIdx) {
                            col.scrollTop = centerIdx * ITEM_H;
                        }
                    }
                    if (state[name] !== newVal) {
                        state[name] = newVal;
                        syncSelectedClass(name, newVal);
                        if (name === 'month' || name === 'year') {
                            renderDays('smooth');
                        }
                        emitChange();
                    }
                }, 70);
            });

            col.addEventListener('click', (e) => {
                const item = e.target.closest('.mod-wheel-item');
                if (!item) return;
                const idx = Array.from(col.children).indexOf(item);
                if (idx >= 0) {
                    col.scrollTo({ top: idx * ITEM_H, behavior: 'smooth' });
                }
            });

            col.addEventListener('wheel', (e) => {
                if (Math.abs(e.deltaY) < 1) return;
                e.preventDefault();
                const dir = e.deltaY > 0 ? 1 : -1;
                col.scrollBy({ top: dir * ITEM_H, behavior: 'smooth' });
            }, { passive: false });
        });

        timeCheck?.addEventListener('change', () => {
            state.useTime = Boolean(timeCheck.checked);
            syncTimeVisibility();
            emitChange();
        });

        rootEl.querySelector('[data-wheel-today]')?.addEventListener('click', () => {
            const cur = new Date();
            state.year = cur.getFullYear();
            state.month = cur.getMonth() + 1;
            state.day = cur.getDate();
            state.hour = cur.getHours();
            state.minute = cur.getMinutes();
            renderAllCols();
            snapNow();
            emitChange();
        });

        rootEl.querySelector('[data-wheel-clear]')?.addEventListener('click', () => {
            if (typeof opts.onClear === 'function') opts.onClear();
        });

        rootEl.querySelector('[data-wheel-apply]')?.addEventListener('click', () => {
            if (typeof opts.onApply === 'function') opts.onApply(getValue());
        });

        setValue(opts.initialValue || '', { hasTimeHint: opts.hasTimeHint });
        return { setValue, getValue, snapNow };
    }

    function mountPillDateTimeInput(inputEl, opts = {}) {
        if (!inputEl) return null;
        const existingWrap = inputEl.closest('.mod-pill-datetime');
        if (existingWrap && existingWrap._pillDtApi) {
            return existingWrap._pillDtApi;
        }

        const timeOnly = opts.timeOnly !== undefined
            ? Boolean(opts.timeOnly)
            : (inputEl.dataset.timeOnly === 'true' || inputEl.dataset.timeOnly === '1');
        const dateOnly = !timeOnly && (opts.dateOnly !== undefined
            ? Boolean(opts.dateOnly)
            : (inputEl.dataset.dateOnly === 'true' || inputEl.dataset.dateOnly === '1'));
        const placeholder = opts.placeholder || inputEl.getAttribute('placeholder') || inputEl.dataset.placeholder || (timeOnly ? 'Uhrzeit wählen' : (dateOnly ? 'Datum wählen' : 'Datum & Uhrzeit wählen'));
        const clearLabel = opts.clearLabel || inputEl.dataset.clearLabel || 'Löschen';
        const defaultUseTime = timeOnly || (dateOnly
            ? false
            : (opts.defaultUseTime !== undefined
                ? Boolean(opts.defaultUseTime)
                : (inputEl.dataset.defaultTime !== 'false')));

        const wasRequired = Boolean(inputEl.required);
        if (wasRequired) {
            inputEl.required = false;
        }

        // Convert native input into hidden value carrier
        inputEl.type = 'hidden';

        const wrap = document.createElement('div');
        wrap.className = 'mod-pill-datetime';

        const trigger = document.createElement('button');
        trigger.type = 'button';
        trigger.className = 'mod-pill-datetime__trigger';
        trigger.setAttribute('aria-expanded', 'false');

        const labelSpan = document.createElement('span');
        labelSpan.className = 'mod-pill-datetime__label';

        const actionsSpan = document.createElement('span');
        actionsSpan.className = 'mod-pill-datetime__actions';

        const clearBtn = document.createElement('button');
        clearBtn.type = 'button';
        clearBtn.className = 'mod-pill-datetime__clear';
        clearBtn.setAttribute('aria-label', clearLabel);
        clearBtn.title = clearLabel;
        clearBtn.innerHTML = '<i class="bi bi-x"></i>';
        clearBtn.hidden = !inputEl.value;

        const calIcon = document.createElement('i');
        calIcon.className = timeOnly ? 'bi bi-clock opacity-75' : 'bi bi-calendar3 opacity-75';
        calIcon.setAttribute('aria-hidden', 'true');

        actionsSpan.appendChild(clearBtn);
        actionsSpan.appendChild(calIcon);
        trigger.appendChild(labelSpan);
        trigger.appendChild(actionsSpan);

        const panel = document.createElement('div');
        panel.className = 'mod-pill-datetime__panel';
        panel.hidden = true;

        const wheelRoot = document.createElement('div');
        panel.appendChild(wheelRoot);

        inputEl.parentNode.insertBefore(wrap, inputEl);
        wrap.appendChild(inputEl);
        wrap.appendChild(trigger);
        wrap.appendChild(panel);

        let picker = null;

        function syncLabel() {
            const val = (inputEl.value || '').trim();
            if (val) {
                labelSpan.textContent = formatDisplayValue(val);
                labelSpan.classList.remove('is-placeholder');
                clearBtn.hidden = wasRequired;
            } else {
                labelSpan.textContent = placeholder;
                labelSpan.classList.add('is-placeholder');
                clearBtn.hidden = true;
            }
        }

        const protoDesc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
        if (protoDesc && protoDesc.get && protoDesc.set) {
            Object.defineProperty(inputEl, 'value', {
                configurable: true,
                enumerable: true,
                get() {
                    return protoDesc.get.call(inputEl);
                },
                set(v) {
                    protoDesc.set.call(inputEl, v == null ? '' : v);
                    syncLabel();
                },
            });
        }

        if (wasRequired && inputEl.form) {
            inputEl.form.addEventListener('submit', (e) => {
                if (!(inputEl.value || '').trim()) {
                    e.preventDefault();
                    trigger.focus();
                    openPanel();
                }
            });
        }

        function setInputVal(nextVal) {
            inputEl.value = nextVal || '';
            syncLabel();
            inputEl.dispatchEvent(new Event('input', { bubbles: true }));
            inputEl.dispatchEvent(new Event('change', { bubbles: true }));
        }

        function positionPanel() {
            const rect = trigger.getBoundingClientRect();
            const panelW = Math.min(330, window.innerWidth - 24);
            const panelH = panel.offsetHeight || 280;
            let left = rect.left;
            if (left + panelW > window.innerWidth - 12) {
                left = Math.max(12, window.innerWidth - panelW - 12);
            }
            if (left < 12) left = 12;
            let top = rect.bottom + 6;
            if (top + panelH > window.innerHeight - 12 && rect.top - panelH - 6 >= 12) {
                top = rect.top - panelH - 6;
            }
            panel.style.left = `${Math.round(left)}px`;
            panel.style.top = `${Math.round(top)}px`;
        }

        function openPanel() {
            document.querySelectorAll('.mod-pill-datetime.is-open').forEach((other) => {
                if (other !== wrap && other._pillDtApi) other._pillDtApi.close();
            });
            if (panel.parentNode !== document.body) {
                document.body.appendChild(panel);
            }
            panel.hidden = false;
            wrap.classList.add('is-open');
            trigger.setAttribute('aria-expanded', 'true');
            if (!picker) {
                picker = createWheelDateTimePicker(wheelRoot, {
                    initialValue: inputEl.value,
                    timeOnly,
                    dateOnly,
                    defaultUseTime,
                    showFooter: true,
                    i18n: opts.i18n,
                    onClear: () => {
                        setInputVal('');
                        closePanel();
                    },
                    onApply: (val) => {
                        setInputVal(val);
                        closePanel();
                    },
                });
            } else {
                picker.setValue(inputEl.value || '');
            }
            positionPanel();
            requestAnimationFrame(() => {
                positionPanel();
                picker?.snapNow();
            });
        }

        function closePanel() {
            panel.hidden = true;
            wrap.classList.remove('is-open');
            trigger.setAttribute('aria-expanded', 'false');
        }

        trigger.addEventListener('click', (e) => {
            if (e.target.closest('.mod-pill-datetime__clear')) return;
            if (panel.hidden) openPanel();
            else closePanel();
        });

        clearBtn.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            setInputVal('');
            if (!panel.hidden) closePanel();
        });

        syncLabel();

        const api = {
            open: openPanel,
            close: closePanel,
            panel,
            setValue: (v) => {
                setInputVal(v);
                if (picker) picker.setValue(v || '');
            },
            getValue: () => inputEl.value,
        };
        wrap._pillDtApi = api;
        panel._pillDtWrap = wrap;
        return api;
    }

    function enhancePillDateTimeInputs(root, opts = {}) {
        const scope = root || document;
        scope.querySelectorAll('input.mod-pill-datetime, input[data-mod-pill-datetime]').forEach((el) => {
            mountPillDateTimeInput(el, opts);
        });
    }

    function closeAllPillDateTimes() {
        document.querySelectorAll('.mod-pill-datetime.is-open').forEach((wrap) => {
            if (wrap._pillDtApi) wrap._pillDtApi.close();
        });
    }

    if (!document.documentElement.dataset.modWheelCloseBound) {
        document.documentElement.dataset.modWheelCloseBound = '1';
        document.addEventListener('click', (e) => {
            if (e.target.closest && (e.target.closest('.mod-pill-datetime') || e.target.closest('.mod-pill-datetime__panel'))) {
                return;
            }
            closeAllPillDateTimes();
        });
        document.addEventListener('hide.bs.modal', closeAllPillDateTimes);
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') {
                closeAllPillDateTimes();
            }
        });
    }

    global.createWheelDateTimePicker = createWheelDateTimePicker;
    global.mountPillDateTimeInput = mountPillDateTimeInput;
    global.enhancePillDateTimeInputs = enhancePillDateTimeInputs;

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', () => enhancePillDateTimeInputs(document));
    } else {
        enhancePillDateTimeInputs(document);
    }
})(window);
