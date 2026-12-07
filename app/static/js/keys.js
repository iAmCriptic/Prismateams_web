/* Schlüsselverwaltung (module_keys) */
(function () {
    'use strict';

    // 1. Mobile Offcanvas schließen
    document.querySelectorAll('[data-keys-dismiss-offcanvas]').forEach(function (el) {
        el.addEventListener('click', function () {
            var offcanvasEl = document.getElementById('keysMobileNav');
            if (offcanvasEl && window.bootstrap) {
                var instance = bootstrap.Offcanvas.getInstance(offcanvasEl);
                if (instance) instance.hide();
            }
        });
    });

    // 2. Directory List / Grid View Toggle (.mod-view-toggle)
    var toggleWrap = document.querySelector('[data-keys-view-toggle]');
    var listView = document.getElementById('keysListView');
    var gridView = document.getElementById('gridView');
    if (toggleWrap && listView && gridView) {
        var btns = toggleWrap.querySelectorAll('[data-view-mode]');
        var setView = function (mode) {
            var isGrid = mode === 'grid';
            listView.classList.toggle('d-none', isGrid);
            gridView.classList.toggle('d-none', !isGrid);
            toggleWrap.setAttribute('data-view', mode);
            btns.forEach(function (b) {
                var active = b.getAttribute('data-view-mode') === mode;
                b.classList.toggle('active', active);
                b.classList.toggle('is-active', active);
            });
            try {
                localStorage.setItem('keys_directory_view', mode);
            } catch (e) {}
        };
        btns.forEach(function (btn) {
            btn.addEventListener('click', function () {
                setView(btn.getAttribute('data-view-mode'));
            });
        });
        try {
            var saved = localStorage.getItem('keys_directory_view');
            if (saved === 'grid' || saved === 'list') setView(saved);
        } catch (e) {}
    }

    // 3. Edit-Modal Prefill (Schlüssel & Ordner)
    document.querySelectorAll('[data-keys-edit-item]').forEach(function (btn) {
        btn.addEventListener('click', function () {
            var modal = document.getElementById('keysItemModal');
            if (!modal) return;
            modal.querySelector('[name="item_id"]').value = btn.dataset.itemId || '';
            modal.querySelector('[name="serial_number"]').value = btn.dataset.serial || '';
            modal.querySelector('[name="tag_number"]').value = btn.dataset.tag || '';
            modal.querySelector('[name="locking_authority"]').value = btn.dataset.authority || '';
            modal.querySelector('[name="vault_location"]').value = btn.dataset.vault || '';
            modal.querySelector('[name="folder_id"]').value = btn.dataset.folderId || '';
            modal.querySelector('[name="description"]').value = btn.dataset.description || '';
            var statusSel = modal.querySelector('[name="status"]');
            if (statusSel && btn.dataset.status) {
                statusSel.value = btn.dataset.status;
            }
        });
    });

    var newKeyModal = document.getElementById('keysItemModal');
    if (newKeyModal) {
        document.querySelectorAll('[data-keys-new-item]').forEach(function (btn) {
            btn.addEventListener('click', function () {
                newKeyModal.querySelector('form').reset();
                newKeyModal.querySelector('[name="item_id"]').value = '';
                var folderInput = newKeyModal.querySelector('[name="folder_id"]');
                if (folderInput && btn.dataset.defaultFolderId) {
                    folderInput.value = btn.dataset.defaultFolderId;
                }
            });
        });
    }

    // 4. Dual Canvas Signature Pad (Finger / Stift / Maus via Pointer Events)
    function initSignaturePad(canvas) {
        var targetId = canvas.getAttribute('data-signature-target');
        var clearSelector = canvas.getAttribute('data-signature-clear');
        var hiddenInput = document.getElementById(targetId);
        var clearBtn = clearSelector ? document.querySelector(clearSelector) : null;
        var ctx = canvas.getContext('2d');
        var drawing = false;
        var hasInk = false;
        var strokes = [];
        var currentStroke = [];

        function resizeCanvas() {
            var rect = canvas.getBoundingClientRect();
            var dpr = window.devicePixelRatio || 1;
            var w = Math.max(240, Math.floor(rect.width));
            var h = Math.max(120, Math.floor(rect.height));
            canvas.width = w * dpr;
            canvas.height = h * dpr;
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            redraw();
        }

        function redraw() {
            ctx.clearRect(0, 0, canvas.width, canvas.height);
            var inkColor = getComputedStyle(canvas).color || '#111111';
            ctx.strokeStyle = inkColor;
            ctx.lineWidth = 2.2;
            ctx.lineCap = 'round';
            ctx.lineJoin = 'round';
            strokes.forEach(function (pts) {
                if (pts.length < 2) return;
                ctx.beginPath();
                ctx.moveTo(pts[0].x, pts[0].y);
                for (var i = 1; i < pts.length; i++) {
                    ctx.lineTo(pts[i].x, pts[i].y);
                }
                ctx.stroke();
            });
        }

        function exportDarkInkPng() {
            if (!hasInk || !strokes.length) return '';
            var rect = canvas.getBoundingClientRect();
            var w = Math.max(240, Math.floor(rect.width));
            var h = Math.max(120, Math.floor(rect.height));
            var off = document.createElement('canvas');
            off.width = w * 2;
            off.height = h * 2;
            var octx = off.getContext('2d');
            octx.scale(2, 2);
            octx.strokeStyle = '#111111';
            octx.lineWidth = 2.4;
            octx.lineCap = 'round';
            octx.lineJoin = 'round';
            strokes.forEach(function (pts) {
                if (pts.length < 2) return;
                octx.beginPath();
                octx.moveTo(pts[0].x, pts[0].y);
                for (var i = 1; i < pts.length; i++) {
                    octx.lineTo(pts[i].x, pts[i].y);
                }
                octx.stroke();
            });
            return off.toDataURL('image/png');
        }

        function pointFromEvent(e) {
            var rect = canvas.getBoundingClientRect();
            return { x: e.clientX - rect.left, y: e.clientY - rect.top };
        }

        canvas.addEventListener('pointerdown', function (e) {
            e.preventDefault();
            canvas.setPointerCapture(e.pointerId);
            drawing = true;
            var pt = pointFromEvent(e);
            currentStroke = [pt];
            strokes.push(currentStroke);
        });

        canvas.addEventListener('pointermove', function (e) {
            if (!drawing) return;
            e.preventDefault();
            var pt = pointFromEvent(e);
            currentStroke.push(pt);
            hasInk = true;
            redraw();
        });

        function finishStroke(e) {
            if (!drawing) return;
            drawing = false;
            if (currentStroke.length === 1) {
                currentStroke.push({ x: currentStroke[0].x + 0.5, y: currentStroke[0].y + 0.5 });
                hasInk = true;
                redraw();
            }
            if (hiddenInput) {
                hiddenInput.value = exportDarkInkPng();
            }
            try {
                canvas.releasePointerCapture(e.pointerId);
            } catch (err) {}
        }

        canvas.addEventListener('pointerup', finishStroke);
        canvas.addEventListener('pointercancel', finishStroke);

        if (clearBtn) {
            clearBtn.addEventListener('click', function () {
                strokes = [];
                hasInk = false;
                redraw();
                if (hiddenInput) hiddenInput.value = '';
            });
        }

        resizeCanvas();
        window.addEventListener('resize', resizeCanvas);
        return {
            sync: function () {
                if (hiddenInput) hiddenInput.value = exportDarkInkPng();
            }
        };
    }

    var pads = [];
    document.querySelectorAll('canvas[data-keys-signature]').forEach(function (c) {
        pads.push(initSignaturePad(c));
    });

    var handoverForm = document.getElementById('keysHandoverForm');
    if (handoverForm) {
        handoverForm.addEventListener('submit', function () {
            pads.forEach(function (p) { p.sync(); });
        });

        // Person-Mode-Umschaltung (Bestehend / Portal-User / Extern)
        var modeRadios = handoverForm.querySelectorAll('[name="person_mode"]');
        var toggleModePanels = function () {
            var active = handoverForm.querySelector('[name="person_mode"]:checked');
            var mode = active ? active.value : 'existing';
            handoverForm.querySelectorAll('[data-person-panel]').forEach(function (panel) {
                var match = panel.getAttribute('data-person-panel') === mode;
                panel.classList.toggle('d-none', !match);
            });
        };
        modeRadios.forEach(function (r) { r.addEventListener('change', toggleModePanels); });
        toggleModePanels();

        // Portal-User Telefonnummer vorausfüllen
        var portalSel = handoverForm.querySelector('[name="portal_user_id"]');
        var portalPhone = handoverForm.querySelector('[name="portal_phone"]');
        if (portalSel && portalPhone) {
            portalSel.addEventListener('change', function () {
                var opt = portalSel.options[portalSel.selectedIndex];
                if (opt && opt.dataset.phone) {
                    portalPhone.value = opt.dataset.phone;
                }
            });
        }

        // Schlüssel-Filter im Übergabeformular
        var keySearch = document.getElementById('keysHandoverKeySearch');
        if (keySearch) {
            keySearch.addEventListener('input', function () {
                var q = keySearch.value.trim().toLowerCase();
                handoverForm.querySelectorAll('[data-key-option]').forEach(function (row) {
                    var hay = (row.getAttribute('data-key-search') || '').toLowerCase();
                    row.classList.toggle('d-none', Boolean(q) && hay.indexOf(q) === -1);
                });
            });
        }
    }
})();
