/**
 * Protokollführung — chips, agenda reorder, Quill editor / autosave
 */
(function () {
    'use strict';

    function escapeHtml(str) {
        return String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }

    function parseNames(raw) {
        return String(raw || '')
            .split(/[\n,;]+/)
            .map(function (s) { return s.trim(); })
            .filter(Boolean);
    }

    function initChipFields() {
        document.querySelectorAll('[data-chip-field]').forEach(function (field) {
            var list = field.querySelector('[data-chip-list]');
            var input = field.querySelector('[data-chip-input]');
            var hidden = field.querySelector('[data-chip-value]');
            if (!list || !input || !hidden) return;

            var names = parseNames(hidden.value);

            function syncHidden() {
                hidden.value = names.join(', ');
            }

            var animateNext = false;

            function render() {
                var prevCount = list.querySelectorAll('.protocols-chip').length;
                list.innerHTML = names.map(function (name, idx) {
                    var enterClass = (animateNext && idx >= prevCount) ? ' is-entering' : '';
                    return (
                        '<span class="protocols-chip' + enterClass + '" data-chip-index="' + idx + '">' +
                        '<span class="protocols-chip-label">' + escapeHtml(name) + '</span>' +
                        '<button type="button" class="protocols-chip-remove" data-chip-remove aria-label="Remove">&times;</button>' +
                        '</span>'
                    );
                }).join('');
                animateNext = false;
                syncHidden();
            }

            function addName(raw) {
                var name = String(raw || '').trim();
                if (!name) return;
                // Split pasted "a, b" into multiple chips
                var added = false;
                parseNames(name).forEach(function (part) {
                    var exists = names.some(function (n) {
                        return n.toLowerCase() === part.toLowerCase();
                    });
                    if (!exists) {
                        names.push(part);
                        added = true;
                    }
                });
                if (added) animateNext = true;
                render();
            }

            function removeAt(idx) {
                if (idx < 0 || idx >= names.length) return;
                names.splice(idx, 1);
                render();
            }

            field.addEventListener('click', function (e) {
                var btn = e.target.closest('[data-chip-remove]');
                if (btn) {
                    e.preventDefault();
                    var chip = btn.closest('[data-chip-index]');
                    if (chip) removeAt(parseInt(chip.getAttribute('data-chip-index'), 10));
                    input.focus();
                    return;
                }
                input.focus();
            });

            input.addEventListener('keydown', function (e) {
                if (e.key === 'Enter' || e.key === ',') {
                    e.preventDefault();
                    addName(input.value);
                    input.value = '';
                    return;
                }
                if (e.key === 'Backspace' && !input.value && names.length) {
                    e.preventDefault();
                    removeAt(names.length - 1);
                }
            });

            input.addEventListener('blur', function () {
                if (input.value.trim()) {
                    addName(input.value);
                    input.value = '';
                }
            });

            input.addEventListener('paste', function (e) {
                var text = (e.clipboardData || window.clipboardData).getData('text');
                if (text && /[,;\n]/.test(text)) {
                    e.preventDefault();
                    addName(text);
                    input.value = '';
                }
            });

            var form = field.closest('form');
            if (form) {
                form.addEventListener('submit', function () {
                    if (input.value.trim()) {
                        addName(input.value);
                        input.value = '';
                    }
                    syncHidden();
                });
            }

            render();
        });
    }

    function initAgenda() {
        var list = document.getElementById('protocolsAgendaList');
        var addBtn = document.getElementById('protocolsAddAgenda');
        var tpl = document.getElementById('protocolsAgendaItemTpl');
        if (!list || !addBtn || !tpl) return;

        function bindRemove(li) {
            var btn = li.querySelector('[data-remove-agenda]');
            if (!btn) return;
            btn.addEventListener('click', function () {
                if (list.querySelectorAll('[data-agenda-item]').length <= 1) {
                    var input = li.querySelector('input[name="titles"]');
                    if (input) input.value = '';
                    return;
                }
                li.remove();
            });
        }

        list.querySelectorAll('[data-agenda-item]').forEach(bindRemove);

        addBtn.addEventListener('click', function () {
            var node = tpl.content.firstElementChild.cloneNode(true);
            node.classList.add('is-entering');
            list.appendChild(node);
            bindRemove(node);
            node.setAttribute('draggable', 'true');
            var input = node.querySelector('input[name="titles"]');
            if (input) input.focus();
            window.setTimeout(function () {
                node.classList.remove('is-entering');
            }, 320);
        });

        var dragEl = null;
        list.querySelectorAll('[data-agenda-item]').forEach(function (li) {
            li.setAttribute('draggable', 'true');
        });

        list.addEventListener('dragstart', function (e) {
            var li = e.target.closest('[data-agenda-item]');
            if (!li) return;
            dragEl = li;
            li.classList.add('is-dragging');
            e.dataTransfer.effectAllowed = 'move';
        });
        list.addEventListener('dragend', function () {
            if (dragEl) dragEl.classList.remove('is-dragging');
            dragEl = null;
        });
        list.addEventListener('dragover', function (e) {
            e.preventDefault();
            var li = e.target.closest('[data-agenda-item]');
            if (!li || li === dragEl || !dragEl) return;
            var rect = li.getBoundingClientRect();
            var before = (e.clientY - rect.top) < rect.height / 2;
            list.insertBefore(dragEl, before ? li : li.nextSibling);
        });

        var observer = new MutationObserver(function () {
            list.querySelectorAll('[data-agenda-item]').forEach(function (li) {
                li.setAttribute('draggable', 'true');
            });
        });
        observer.observe(list, { childList: true });
    }

    function initQuillEditor() {
        var editorEl = document.getElementById('protocolsEditor');
        var form = document.getElementById('protocolsItemForm');
        var hidden = document.getElementById('contentHtml');
        if (!editorEl || !form || !hidden || typeof Quill === 'undefined') return;

        var toolbarOptions = [
            [{ size: ['small', false, 'large', 'huge'] }],
            ['bold', 'italic', 'underline', 'strike'],
            [{ color: [] }, { background: [] }],
            [{ list: 'ordered' }, { list: 'bullet' }],
            [{ align: [] }],
            ['blockquote'],
            ['table'],
            ['clean'],
        ];

        var toolbarEl = document.getElementById('protocolsEditorToolbar');
        var modules = {
            toolbar: {
                container: toolbarEl || toolbarOptions,
                handlers: {
                    table: function () {
                        insertFallbackTable(this.quill);
                    },
                },
            },
        };

        if (toolbarEl) {
            // Build toolbar DOM from config into our dedicated pill surface
            toolbarEl.innerHTML = '';
            toolbarOptions.forEach(function (group) {
                var formats = document.createElement('span');
                formats.className = 'ql-formats';
                group.forEach(function (item) {
                    if (typeof item === 'string') {
                        var btn = document.createElement('button');
                        btn.type = 'button';
                        btn.className = 'ql-' + item;
                        formats.appendChild(btn);
                    } else if (item && typeof item === 'object') {
                        Object.keys(item).forEach(function (key) {
                            var val = item[key];
                            if (Array.isArray(val)) {
                                var select = document.createElement('select');
                                select.className = 'ql-' + key;
                                val.forEach(function (v) {
                                    var opt = document.createElement('option');
                                    if (v === false) {
                                        opt.setAttribute('selected', 'selected');
                                    } else {
                                        opt.setAttribute('value', v);
                                    }
                                    select.appendChild(opt);
                                });
                                formats.appendChild(select);
                            } else {
                                var b = document.createElement('button');
                                b.type = 'button';
                                b.className = 'ql-' + key;
                                if (val !== true && val != null) b.setAttribute('value', val);
                                formats.appendChild(b);
                            }
                        });
                    }
                });
                toolbarEl.appendChild(formats);
            });
        }

        var quill = new Quill('#protocolsEditor', {
            theme: 'snow',
            modules: modules,
            placeholder: '',
        });

        styleToolbarIcons(quill);
        polishToolbarChrome(quill);

        var initial = window.PROTOCOLS_INITIAL_HTML || '';
        if (initial) {
            try {
                quill.clipboard.dangerouslyPasteHTML(initial);
            } catch (e) {
                quill.root.innerHTML = initial;
            }
        }

        function syncHidden() {
            hidden.value = quill.root.innerHTML;
        }

        syncHidden();

        var statusEl = document.getElementById('protocolsAutosaveStatus');
        var autosaveUrl = form.getAttribute('data-autosave-url');
        var timer = null;
        var inFlightSave = null;
        var i18n = window.PROTOCOLS_I18N || {};

        function getCsrfToken() {
            if (window.PrismateamsCsrf && typeof window.PrismateamsCsrf.getToken === 'function') {
                return window.PrismateamsCsrf.getToken();
            }
            var meta = document.querySelector('meta[name="csrf-token"]');
            return (meta && meta.content) ? meta.content : '';
        }

        function autosave() {
            if (timer) {
                clearTimeout(timer);
                timer = null;
            }
            syncHidden();
            if (!autosaveUrl) return Promise.resolve();
            if (statusEl) statusEl.textContent = i18n.saving || '';
            var titleInput = document.getElementById('itemTitle');
            var payload = JSON.stringify({
                title: titleInput ? titleInput.value : '',
                content_html: hidden.value,
            });
            var headers = {
                'Content-Type': 'application/json',
                'X-Requested-With': 'XMLHttpRequest',
            };
            var csrfToken = getCsrfToken();
            if (csrfToken) {
                headers['X-CSRFToken'] = csrfToken;
            }
            var req = fetch(autosaveUrl, {
                method: 'POST',
                headers: headers,
                body: payload,
                credentials: 'same-origin',
            })
                .then(function (r) {
                    if (!r.ok) throw new Error('autosave_failed');
                    return r.json();
                })
                .then(function (data) {
                    if (data && data.ok && statusEl) {
                        statusEl.textContent = i18n.autosaved || '';
                    }
                })
                .catch(function () { /* ignore */ })
                .finally(function () {
                    if (inFlightSave === req) {
                        inFlightSave = null;
                    }
                });
            inFlightSave = req;
            return req;
        }

        function scheduleAutosave() {
            syncHidden();
            if (timer) clearTimeout(timer);
            timer = setTimeout(autosave, 1200);
        }

        quill.on('text-change', scheduleAutosave);
        var titleInput = document.getElementById('itemTitle');
        if (titleInput) titleInput.addEventListener('input', scheduleAutosave);

        initQuillImageResizer(quill, function () {
            syncHidden();
            scheduleAutosave();
        });

        document.querySelectorAll('button[form="protocolsItemForm"], #protocolsItemForm button[type="submit"]').forEach(function (btn) {
            btn.addEventListener('click', function () {
                syncHidden();
            });
        });

        form.addEventListener('submit', function () {
            if (timer) {
                clearTimeout(timer);
                timer = null;
            }
            syncHidden();
        });

        // Always save before navigating via TOP-pills, step-links, or back/close buttons
        var workspace = form.closest('.protocols-workspace--editor');
        if (workspace) {
            workspace.addEventListener('click', function (e) {
                var link = e.target.closest('a[href]');
                if (!link || link.target === '_blank' || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
                e.preventDefault();
                var href = link.href;
                var waitForInFlight = inFlightSave ? inFlightSave.catch(function () {}) : Promise.resolve();
                waitForInFlight
                    .then(function () {
                        return autosave();
                    })
                    .finally(function () {
                        window.location.href = href;
                    });
            });
        }
    }

    function initQuillImageResizer(quill, onChange) {
        var surface = quill.root.closest('.protocols-editor-surface');
        if (!surface) return;

        var overlay = document.createElement('div');
        overlay.className = 'protocols-img-resizer';
        overlay.hidden = true;
        overlay.innerHTML =
            '<div class="protocols-img-resizer__bar">' +
            '<button type="button" data-pct="25">25%</button>' +
            '<button type="button" data-pct="50">50%</button>' +
            '<button type="button" data-pct="75">75%</button>' +
            '<button type="button" data-pct="100">100%</button>' +
            '</div>' +
            '<span class="protocols-img-resizer__handle" title="Größe ändern"></span>';
        surface.appendChild(overlay);

        var activeImg = null;

        function positionOverlay() {
            if (!activeImg || !document.body.contains(activeImg)) {
                overlay.hidden = true;
                activeImg = null;
                return;
            }
            var sRect = surface.getBoundingClientRect();
            var iRect = activeImg.getBoundingClientRect();
            overlay.style.left = (iRect.left - sRect.left) + 'px';
            overlay.style.top = (iRect.top - sRect.top) + 'px';
            overlay.style.width = iRect.width + 'px';
            overlay.style.height = iRect.height + 'px';
            overlay.hidden = false;
        }

        function hideOverlay() {
            overlay.hidden = true;
            activeImg = null;
        }

        function applyWidth(px) {
            if (!activeImg) return;
            var clamped = Math.max(48, Math.min(Math.round(px), quill.root.clientWidth - 24));
            activeImg.setAttribute('width', String(clamped));
            activeImg.removeAttribute('height');
            positionOverlay();
            if (typeof onChange === 'function') onChange();
        }

        quill.root.addEventListener('click', function (e) {
            var img = e.target.closest('img');
            if (img) {
                activeImg = img;
                positionOverlay();
            } else {
                hideOverlay();
            }
        });

        quill.root.addEventListener('scroll', function () {
            if (activeImg) positionOverlay();
        });

        document.addEventListener('click', function (e) {
            if (!activeImg) return;
            if (e.target.closest('.protocols-img-resizer') || e.target === activeImg) return;
            if (!e.target.closest('.ql-editor')) hideOverlay();
        });

        overlay.querySelectorAll('[data-pct]').forEach(function (btn) {
            btn.addEventListener('click', function (e) {
                e.preventDefault();
                e.stopPropagation();
                if (!activeImg) return;
                var pct = parseInt(btn.getAttribute('data-pct'), 10) / 100;
                var maxW = Math.max(120, quill.root.clientWidth - 32);
                applyWidth(maxW * pct);
            });
        });

        var handle = overlay.querySelector('.protocols-img-resizer__handle');
        if (handle) {
            handle.addEventListener('mousedown', function (e) {
                if (!activeImg) return;
                e.preventDefault();
                e.stopPropagation();
                var startX = e.clientX;
                var startW = activeImg.getBoundingClientRect().width;

                function onMove(ev) {
                    applyWidth(startW + (ev.clientX - startX));
                }

                function onUp() {
                    document.removeEventListener('mousemove', onMove);
                    document.removeEventListener('mouseup', onUp);
                }

                document.addEventListener('mousemove', onMove);
                document.addEventListener('mouseup', onUp);
            });
        }
    }

    function insertFallbackTable(quill) {
        var range = quill.getSelection(true) || { index: quill.getLength(), length: 0 };
        var html =
            '<table class="protocols-ql-table"><tbody>' +
            '<tr><td><br></td><td><br></td><td><br></td></tr>' +
            '<tr><td><br></td><td><br></td><td><br></td></tr>' +
            '<tr><td><br></td><td><br></td><td><br></td></tr>' +
            '</tbody></table><p><br></p>';
        quill.clipboard.dangerouslyPasteHTML(range.index, html, 'user');
        quill.setSelection(range.index + 1, 0, 'silent');
    }

    function styleToolbarIcons(quill) {
        var toolbar = quill.getModule('toolbar');
        if (!toolbar || !toolbar.container) return;
        var i18n = window.PROTOCOLS_I18N || {};
        var tableBtn = toolbar.container.querySelector('.ql-table');
        if (tableBtn && !tableBtn.querySelector('svg, i')) {
            tableBtn.setAttribute('title', i18n.table || 'Tabelle');
            tableBtn.innerHTML = '<i class="bi bi-table" aria-hidden="true"></i>';
        }
        var colorBtn = toolbar.container.querySelector('.ql-color .ql-picker-label');
        if (colorBtn) colorBtn.setAttribute('title', i18n.color || 'Schriftfarbe');
        var bgBtn = toolbar.container.querySelector('.ql-background .ql-picker-label');
        if (bgBtn) bgBtn.setAttribute('title', i18n.highlight || 'Textmarker');
        var sizeBtn = toolbar.container.querySelector('.ql-size .ql-picker-label');
        if (sizeBtn) sizeBtn.setAttribute('title', i18n.size || 'Schriftgröße');

        // Localized size picker labels (Quill uses CSS ::before content)
        var styleId = 'protocols-ql-size-i18n';
        if (!document.getElementById(styleId)) {
            var style = document.createElement('style');
            style.id = styleId;
            var normal = i18n.size_normal || 'Normal';
            var small = i18n.size_small || 'Klein';
            var large = i18n.size_large || 'Groß';
            var huge = i18n.size_huge || 'Sehr groß';
            style.textContent =
                '.protocols-editor-surface .ql-toolbar .ql-picker.ql-size .ql-picker-label::before,' +
                '.protocols-editor-surface .ql-toolbar .ql-picker.ql-size .ql-picker-item::before,' +
                '#protocolsEditorToolbar .ql-picker.ql-size .ql-picker-label::before,' +
                '#protocolsEditorToolbar .ql-picker.ql-size .ql-picker-item::before{content:' + JSON.stringify(normal) + ';}' +
                '.protocols-editor-surface .ql-toolbar .ql-picker.ql-size .ql-picker-label[data-value="small"]::before,' +
                '.protocols-editor-surface .ql-toolbar .ql-picker.ql-size .ql-picker-item[data-value="small"]::before,' +
                '#protocolsEditorToolbar .ql-picker.ql-size .ql-picker-label[data-value="small"]::before,' +
                '#protocolsEditorToolbar .ql-picker.ql-size .ql-picker-item[data-value="small"]::before{content:' + JSON.stringify(small) + ';}' +
                '.protocols-editor-surface .ql-toolbar .ql-picker.ql-size .ql-picker-label[data-value="large"]::before,' +
                '.protocols-editor-surface .ql-toolbar .ql-picker.ql-size .ql-picker-item[data-value="large"]::before,' +
                '#protocolsEditorToolbar .ql-picker.ql-size .ql-picker-label[data-value="large"]::before,' +
                '#protocolsEditorToolbar .ql-picker.ql-size .ql-picker-item[data-value="large"]::before{content:' + JSON.stringify(large) + ';}' +
                '.protocols-editor-surface .ql-toolbar .ql-picker.ql-size .ql-picker-label[data-value="huge"]::before,' +
                '.protocols-editor-surface .ql-toolbar .ql-picker.ql-size .ql-picker-item[data-value="huge"]::before,' +
                '#protocolsEditorToolbar .ql-picker.ql-size .ql-picker-label[data-value="huge"]::before,' +
                '#protocolsEditorToolbar .ql-picker.ql-size .ql-picker-item[data-value="huge"]::before{content:' + JSON.stringify(huge) + ';}';
            document.head.appendChild(style);
        }
    }

    function polishToolbarChrome(quill) {
        var toolbar = quill.getModule('toolbar');
        var el = (toolbar && toolbar.container) || document.getElementById('protocolsEditorToolbar');
        if (!el) return;
        el.classList.add('protocols-ql-toolbar', 'ql-toolbar', 'ql-snow');
    }

    function initAttendanceChecklist() {
        var container = document.querySelector('[data-attendance-checklist]');
        if (!container) return;

        var rows = container.querySelectorAll('[data-attendance-row]');

        function setRowStatus(row, status) {
            var checkbox = row.querySelector('[data-member-present]');
            var statusInput = row.querySelector('[data-member-status]');
            var pills = row.querySelectorAll('[data-absent-choice]');
            var threePills = row.querySelectorAll('[data-status-choice]');
            if (!statusInput) return;

            if (threePills.length && !checkbox) {
                var normalized = (status === 'present' || status === 'excused') ? status : 'absent';
                statusInput.value = normalized;
                row.classList.toggle('is-present', normalized === 'present');
                threePills.forEach(function (pill) {
                    pill.classList.toggle('is-selected', pill.getAttribute('data-status-choice') === normalized);
                });
                return;
            }

            if (!checkbox) return;

            if (status === 'present') {
                checkbox.checked = true;
                row.classList.add('is-present');
                statusInput.value = 'present';
            } else {
                checkbox.checked = false;
                row.classList.remove('is-present');
                var choice = status === 'excused' ? 'excused' : 'absent';
                statusInput.value = choice;
                pills.forEach(function (pill) {
                    pill.classList.toggle('is-selected', pill.getAttribute('data-absent-choice') === choice);
                });
            }
        }

        rows.forEach(function (row) {
            var checkbox = row.querySelector('[data-member-present]');
            var pills = row.querySelectorAll('[data-absent-choice]');
            var threePills = row.querySelectorAll('[data-status-choice]');
            if (checkbox) {
                checkbox.addEventListener('change', function () {
                    if (checkbox.checked) {
                        setRowStatus(row, 'present');
                    } else {
                        var selected = row.querySelector('[data-absent-choice].is-selected');
                        setRowStatus(row, selected ? selected.getAttribute('data-absent-choice') : 'absent');
                    }
                });
            }
            pills.forEach(function (pill) {
                pill.addEventListener('click', function () {
                    var choice = pill.getAttribute('data-absent-choice') || 'absent';
                    setRowStatus(row, choice);
                });
            });
            threePills.forEach(function (pill) {
                pill.addEventListener('click', function () {
                    var choice = pill.getAttribute('data-status-choice') || 'absent';
                    setRowStatus(row, choice);
                });
            });
        });

        container.querySelectorAll('[data-attendance-all]').forEach(function (btn) {
            btn.addEventListener('click', function () {
                var target = btn.getAttribute('data-attendance-all');
                rows.forEach(function (row) {
                    setRowStatus(row, target === 'present' ? 'present' : 'absent');
                });
            });
        });
    }

    function getCsrfTokenValue() {
        if (window.PrismateamsCsrf && typeof window.PrismateamsCsrf.getToken === 'function') {
            return window.PrismateamsCsrf.getToken();
        }
        var meta = document.querySelector('meta[name="csrf-token"]');
        return (meta && meta.content) ? meta.content : '';
    }

    function initProgressRail() {
        var activeStep = document.querySelector('.protocols-progress-rail .protocols-progress-step.is-active');
        if (activeStep && typeof activeStep.scrollIntoView === 'function') {
            activeStep.scrollIntoView({ block: 'nearest' });
        }

        document.querySelectorAll('[data-protocols-progress-mobile]').forEach(function (wrap) {
            var toggle = wrap.querySelector('[data-protocols-progress-toggle]');
            var drawer = wrap.querySelector('.protocols-progress-mobile-drawer');
            if (!toggle || !drawer) return;
            toggle.addEventListener('click', function () {
                var expanded = toggle.getAttribute('aria-expanded') === 'true';
                toggle.setAttribute('aria-expanded', expanded ? 'false' : 'true');
                drawer.hidden = expanded;
            });
        });
    }

    function initQuickAddTopModal() {
        var modal = document.getElementById('protocolsQuickAddTopModal');
        var form = document.getElementById('protocolsQuickAddTopForm');
        var input = document.getElementById('protocolsQuickAddTopInput');
        var titleEl = document.getElementById('protocolsQuickAddProtocolTitle');
        if (!modal || !form || !input) return;

        document.addEventListener('click', function (e) {
            var trigger = e.target.closest('[data-quick-add-top]');
            if (!trigger) return;
            form.setAttribute('action', trigger.getAttribute('data-action-url') || '');
            if (titleEl) titleEl.textContent = trigger.getAttribute('data-protocol-title') || '';
            input.value = '';
        });

        modal.addEventListener('shown.bs.modal', function () {
            input.focus();
        });
    }

    function initPublicAgendaModal() {
        var modal = document.getElementById('protocolsPublicAgendaModal');
        var sw = document.getElementById('protocolsPublicAgendaSwitch');
        var linkWrap = document.getElementById('protocolsPublicAgendaLinkWrap');
        var urlInput = document.getElementById('protocolsPublicAgendaUrl');
        var copyBtn = document.getElementById('protocolsPublicAgendaCopyBtn');
        var copiedHint = document.getElementById('protocolsPublicAgendaCopied');
        if (!modal || !sw || !linkWrap || !urlInput) return;

        var activeTrigger = null;

        function applyState(enabled, url) {
            sw.checked = Boolean(enabled);
            urlInput.value = url || '';
            linkWrap.hidden = !enabled || !url;
            if (copiedHint) copiedHint.hidden = true;
            if (activeTrigger) {
                activeTrigger.setAttribute('data-enabled', enabled ? '1' : '0');
                if (url) activeTrigger.setAttribute('data-public-url', url);
            }
        }

        document.addEventListener('click', function (e) {
            var trigger = e.target.closest('[data-public-agenda-btn]');
            if (!trigger) return;
            activeTrigger = trigger;
            applyState(
                trigger.getAttribute('data-enabled') === '1',
                trigger.getAttribute('data-public-url') || ''
            );
        });

        sw.addEventListener('change', function () {
            if (!activeTrigger) return;
            var toggleUrl = activeTrigger.getAttribute('data-toggle-url');
            if (!toggleUrl) return;
            var desired = sw.checked;
            sw.disabled = true;
            var headers = {
                'Content-Type': 'application/json',
                'X-Requested-With': 'XMLHttpRequest',
            };
            var csrf = getCsrfTokenValue();
            if (csrf) headers['X-CSRFToken'] = csrf;
            fetch(toggleUrl, {
                method: 'POST',
                headers: headers,
                credentials: 'same-origin',
                body: JSON.stringify({ enabled: desired }),
            })
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    if (data && data.ok) {
                        applyState(data.enabled, data.url);
                    }
                })
                .catch(function () {
                    sw.checked = !desired;
                })
                .finally(function () {
                    sw.disabled = false;
                });
        });

        if (copyBtn) {
            copyBtn.addEventListener('click', function () {
                var val = urlInput.value;
                if (!val) return;
                if (navigator.clipboard && navigator.clipboard.writeText) {
                    navigator.clipboard.writeText(val).then(function () {
                        if (copiedHint) copiedHint.hidden = false;
                    });
                } else {
                    urlInput.select();
                    document.execCommand('copy');
                    if (copiedHint) copiedHint.hidden = false;
                }
            });
        }
    }

    function initRailQuickAdd() {
        document.querySelectorAll('[data-rail-add-top]').forEach(function (wrap) {
            var toggle = wrap.querySelector('[data-rail-add-toggle]');
            var box = wrap.querySelector('[data-rail-add-box]');
            var input = wrap.querySelector('[data-rail-add-input]');
            var insertUrl = wrap.getAttribute('data-insert-url');
            var activeItemId = wrap.getAttribute('data-active-item-id') || '';
            if (!toggle || !box || !input || !insertUrl) return;

            toggle.addEventListener('click', function () {
                var expanded = toggle.getAttribute('aria-expanded') === 'true';
                toggle.setAttribute('aria-expanded', expanded ? 'false' : 'true');
                box.hidden = expanded;
                if (!expanded) input.focus();
            });

            function submitInsert(mode) {
                var title = (input.value || '').trim();
                if (!title) {
                    input.focus();
                    return;
                }
                var buttons = box.querySelectorAll('button');
                buttons.forEach(function (b) { b.disabled = true; });

                var saveFirst = Promise.resolve();
                var itemForm = document.getElementById('protocolsItemForm');
                if (itemForm) {
                    var autosaveUrl = itemForm.getAttribute('data-autosave-url');
                    var titleInput = document.getElementById('itemTitle');
                    var hidden = document.getElementById('contentHtml');
                    if (autosaveUrl) {
                        var headersSave = { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' };
                        var csrfSave = getCsrfTokenValue();
                        if (csrfSave) headersSave['X-CSRFToken'] = csrfSave;
                        saveFirst = fetch(autosaveUrl, {
                            method: 'POST',
                            headers: headersSave,
                            credentials: 'same-origin',
                            body: JSON.stringify({
                                title: titleInput ? titleInput.value : '',
                                content_html: hidden ? hidden.value : '',
                            }),
                        }).catch(function () {});
                    }
                }

                var headers = {
                    'Content-Type': 'application/json',
                    'X-Requested-With': 'XMLHttpRequest',
                };
                var csrf = getCsrfTokenValue();
                if (csrf) headers['X-CSRFToken'] = csrf;

                saveFirst
                    .then(function () {
                        return fetch(insertUrl, {
                            method: 'POST',
                            headers: headers,
                            credentials: 'same-origin',
                            body: JSON.stringify({
                                title: title,
                                after_item_id: (mode === 'after' && activeItemId) ? activeItemId : null,
                            }),
                        });
                    })
                    .then(function (r) { return r.json(); })
                    .then(function (data) {
                        if (data && data.ok) {
                            window.location.reload();
                        } else {
                            buttons.forEach(function (b) { b.disabled = false; });
                        }
                    })
                    .catch(function () {
                        buttons.forEach(function (b) { b.disabled = false; });
                    });
            }

            box.querySelectorAll('[data-rail-insert]').forEach(function (btn) {
                btn.addEventListener('click', function () {
                    submitInsert(btn.getAttribute('data-rail-insert') || 'end');
                });
            });

            input.addEventListener('keydown', function (e) {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    submitInsert(activeItemId ? 'after' : 'end');
                }
            });
        });
    }

    function initPlanPublicCard() {
        var card = document.querySelector('[data-plan-public-card]');
        if (!card) return;
        var toggleUrl = card.getAttribute('data-toggle-url');
        var sw = document.getElementById('planPublicAgendaSwitch');
        var linkWrap = document.getElementById('planPublicAgendaLinkWrap');
        var urlInput = document.getElementById('planPublicAgendaUrl');
        var copyBtn = document.getElementById('planPublicAgendaCopyBtn');
        var copiedHint = document.getElementById('planPublicAgendaCopied');
        if (!toggleUrl || !sw || !linkWrap || !urlInput) return;

        sw.addEventListener('change', function () {
            var desired = sw.checked;
            sw.disabled = true;
            var headers = { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' };
            var csrf = getCsrfTokenValue();
            if (csrf) headers['X-CSRFToken'] = csrf;
            fetch(toggleUrl, {
                method: 'POST',
                headers: headers,
                credentials: 'same-origin',
                body: JSON.stringify({ enabled: desired }),
            })
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    if (data && data.ok) {
                        sw.checked = Boolean(data.enabled);
                        urlInput.value = data.url || '';
                        linkWrap.hidden = !data.enabled || !data.url;
                        if (copiedHint) copiedHint.hidden = true;
                    }
                })
                .catch(function () {
                    sw.checked = !desired;
                })
                .finally(function () {
                    sw.disabled = false;
                });
        });

        if (copyBtn) {
            copyBtn.addEventListener('click', function () {
                var val = urlInput.value;
                if (!val) return;
                if (navigator.clipboard && navigator.clipboard.writeText) {
                    navigator.clipboard.writeText(val).then(function () {
                        if (copiedHint) copiedHint.hidden = false;
                    });
                } else {
                    urlInput.select();
                    document.execCommand('copy');
                    if (copiedHint) copiedHint.hidden = false;
                }
            });
        }
    }

    function initDashboardControls() {
        document.querySelectorAll('[data-protocols-folder-create-toggle]').forEach(function (btn) {
            var targetId = btn.getAttribute('data-protocols-folder-create-toggle');
            var form = targetId ? document.getElementById(targetId) : null;
            if (!form) return;
            btn.addEventListener('click', function () {
                form.hidden = !form.hidden;
                if (!form.hidden) {
                    var input = form.querySelector('input[name="name"]');
                    if (input) input.focus();
                }
            });
        });

        document.querySelectorAll('[data-protocols-folder-edit]').forEach(function (btn) {
            var targetId = btn.getAttribute('data-protocols-folder-edit');
            var box = targetId ? document.getElementById(targetId) : null;
            if (!box) return;
            btn.addEventListener('click', function (e) {
                e.preventDefault();
                e.stopPropagation();
                box.hidden = !box.hidden;
            });
        });

        var listView = document.getElementById('protocolsListView');
        var gridView = document.getElementById('gridView');
        var toggles = document.querySelectorAll('[data-protocols-view-toggle]');
        if (listView && gridView && toggles.length) {
            function setView(mode) {
                var isGrid = mode === 'grid';
                listView.hidden = isGrid;
                gridView.hidden = !isGrid;
                toggles.forEach(function (t) {
                    t.setAttribute('data-view', isGrid ? 'grid' : 'list');
                    t.querySelectorAll('.mod-view-toggle__btn').forEach(function (b) {
                        var active = b.getAttribute('data-view-mode') === (isGrid ? 'grid' : 'list');
                        b.classList.toggle('active', active);
                        b.classList.toggle('is-active', active);
                    });
                });
                try {
                    localStorage.setItem('protocols_view_mode', isGrid ? 'grid' : 'list');
                } catch (err) { /* ignore */ }
            }

            var savedMode = 'list';
            try {
                savedMode = localStorage.getItem('protocols_view_mode') || 'list';
            } catch (err) { /* ignore */ }
            setView(savedMode === 'grid' ? 'grid' : 'list');

            toggles.forEach(function (t) {
                t.querySelectorAll('[data-view-mode]').forEach(function (btn) {
                    btn.addEventListener('click', function () {
                        setView(btn.getAttribute('data-view-mode') || 'list');
                    });
                });
            });
        }
    }

    function initProtocolDragDrop() {
        var draggedMoveUrl = '';
        document.addEventListener('dragstart', function (e) {
            var item = e.target.closest('[data-protocol-id][data-move-url]');
            if (!item) return;
            draggedMoveUrl = item.getAttribute('data-move-url') || '';
            if (e.dataTransfer) {
                e.dataTransfer.effectAllowed = 'move';
                e.dataTransfer.setData('text/plain', item.getAttribute('data-protocol-id') || '');
            }
            item.classList.add('is-dragging');
        });

        document.addEventListener('dragend', function (e) {
            var item = e.target.closest('[data-protocol-id]');
            if (item) item.classList.remove('is-dragging');
            draggedMoveUrl = '';
            document.querySelectorAll('[data-protocol-dropzone].is-drop-target').forEach(function (dz) {
                dz.classList.remove('is-drop-target');
            });
        });

        document.querySelectorAll('[data-protocol-dropzone]').forEach(function (dz) {
            dz.addEventListener('dragover', function (e) {
                if (!draggedMoveUrl) return;
                e.preventDefault();
                if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
                dz.classList.add('is-drop-target');
            });
            dz.addEventListener('dragleave', function () {
                dz.classList.remove('is-drop-target');
            });
            dz.addEventListener('drop', function (e) {
                if (!draggedMoveUrl) return;
                e.preventDefault();
                dz.classList.remove('is-drop-target');
                var headers = { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' };
                var csrf = getCsrfTokenValue();
                if (csrf) headers['X-CSRFToken'] = csrf;
                fetch(draggedMoveUrl, {
                    method: 'POST',
                    headers: headers,
                    credentials: 'same-origin',
                    body: JSON.stringify({
                        folder_id: dz.getAttribute('data-drop-folder-id') || '',
                        scope: dz.getAttribute('data-drop-scope') || '',
                    }),
                })
                    .then(function (r) { return r.json(); })
                    .then(function (data) {
                        if (data && data.ok) window.location.reload();
                    })
                    .catch(function () {});
            });
        });
    }

    function initMoveProtocolModal() {
        var modal = document.getElementById('protocolsMoveModal');
        var form = document.getElementById('protocolsMoveForm');
        var select = document.getElementById('protocolsMoveTargetSelect');
        var titleEl = document.getElementById('protocolsMoveProtocolTitle');
        if (!modal || !form || !select) return;

        document.addEventListener('click', function (e) {
            var trigger = e.target.closest('[data-move-protocol-btn]');
            if (!trigger) return;
            form.setAttribute('action', trigger.getAttribute('data-move-url') || '');
            if (titleEl) titleEl.textContent = trigger.getAttribute('data-protocol-title') || '';
            var currentTarget = trigger.getAttribute('data-current-target') || '';
            if (currentTarget) {
                select.value = currentTarget;
                select.dispatchEvent(new Event('change', { bubbles: true }));
            }
        });
    }

    document.addEventListener('DOMContentLoaded', function () {
        initChipFields();
        initAgenda();
        initAttendanceChecklist();
        initQuillEditor();
        initProgressRail();
        initRailQuickAdd();
        initPlanPublicCard();
        initQuickAddTopModal();
        initPublicAgendaModal();
        initMoveProtocolModal();
        initDashboardControls();
        initProtocolDragDrop();
    });
})();
