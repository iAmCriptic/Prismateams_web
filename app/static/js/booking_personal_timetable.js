/* Interactive Timetable for Booking Module */
document.addEventListener('DOMContentLoaded', function () {
    const appEl = document.getElementById('bpTimetableApp');
    const payloadEl = document.getElementById('bpTtPayload');
    if (!appEl || !payloadEl) return;

    let state = {};
    try {
        state = JSON.parse(payloadEl.textContent);
    } catch (e) {
        console.error('Timetable payload parse error:', e);
        return;
    }

    const eventId = state.eventId;
    let activeDayId = Number(appEl.dataset.activeDayId) || (state.days[0]?.id || null);
    let selectedStageId = appEl.dataset.selectedStageId ? Number(appEl.dataset.selectedStageId) : null;
    let currentMode = appEl.dataset.mode || 'internal'; // 'public' | 'internal'
    let currentView = 'grid'; // 'grid' | 'list'
    let zoomPct = 100;
    let searchQuery = '';
    let dragPayload = null;

    const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
    function getHeaders() {
        const h = { 'Content-Type': 'application/json' };
        if (csrfToken) h['X-CSRFToken'] = csrfToken;
        return h;
    }

    function escapeHtml(str) {
        const div = document.createElement('div');
        div.textContent = str == null ? '' : String(str);
        return div.innerHTML;
    }

    function minutesToHHMM(min) {
        const total = ((parseInt(min, 10) || 0) % (24 * 60) + 24 * 60) % (24 * 60);
        const h = Math.floor(total / 60);
        const m = total % 60;
        return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`;
    }

    function getActiveDay() {
        return state.days.find(d => d.id === activeDayId) || state.days[0] || { id: null, start_hour: 10, end_hour: 26 };
    }

    function getVisibleStages() {
        if (selectedStageId) {
            return state.stages.filter(s => s.id === selectedStageId);
        }
        return state.stages;
    }

    function isSlotVisibleInMode(slot) {
        if (currentMode === 'internal') return true;
        return Boolean(slot.is_public) && slot.slot_type !== 'changeover' && slot.slot_type !== 'soundcheck';
    }

    function setStatus(text, isErr = false) {
        const el = document.getElementById('bpTtSaveStatus');
        if (!el) return;
        el.innerHTML = isErr
            ? `<i class="bi bi-exclamation-triangle text-danger me-1"></i>${escapeHtml(text)}`
            : `<i class="bi bi-check2-circle text-success me-1"></i>${escapeHtml(text)}`;
    }

    function refreshScheduledFlags() {
        const scheduledIds = new Set(state.slots.filter(s => s.entry_id).map(s => s.entry_id));
        state.pool.forEach(p => {
            p.is_scheduled = scheduledIds.has(p.id);
        });
    }

    function updatePdfLinks() {
        document.querySelectorAll('.bp-tt-pdf-current-group').forEach(el => {
            el.classList.toggle('d-none', !selectedStageId);
        });
        document.querySelectorAll('.bp-tt-pdf-link').forEach(link => {
            const pdfMode = link.dataset.pdfMode || 'public';
            const scope = link.dataset.pdfScope || 'all';
            const params = new URLSearchParams({ mode: pdfMode });
            if (scope === 'current' && selectedStageId) {
                params.set('stage_id', String(selectedStageId));
            } else if (scope === 'per_stage') {
                params.set('scope', 'per_stage');
            }
            link.href = `/booking-personal/event/${eventId}/timetable/export/pdf?${params.toString()}`;
        });
    }

    // -----------------------------------------------------------------
    // POOL RENDERING
    // -----------------------------------------------------------------
    function renderPool() {
        const listEl = document.getElementById('bpTtPoolList');
        const countEl = document.getElementById('bpTtPoolUnscheduledCount');
        if (!listEl) return;

        const q = searchQuery.trim().toLowerCase();
        const filtered = state.pool.filter(p => !q || p.name.toLowerCase().includes(q) || (p.areas || []).some(a => a.toLowerCase().includes(q)));
        const unscheduledCount = state.pool.filter(p => !p.is_scheduled).length;
        if (countEl) countEl.textContent = `${unscheduledCount} noch ohne Zeit`;

        const groups = new Map();
        filtered.forEach(p => {
            const key = p.status || 'Sonstige';
            if (!groups.has(key)) groups.set(key, []);
            groups.get(key).push(p);
        });

        if (filtered.length === 0) {
            listEl.innerHTML = `<div class="text-muted small text-center py-4">Keine Acts im Pool gefunden.</div>`;
            return;
        }

        let html = '';
        groups.forEach((items, statusLabel) => {
            html += `<div class="mb-3">
                <div class="text-uppercase small fw-bold text-muted px-1 mb-1.5 d-flex justify-content-between" style="font-size:0.7rem; letter-spacing:0.04em;">
                    <span>${escapeHtml(statusLabel)}</span>
                    <span>${items.length}</span>
                </div>
                <div class="d-flex flex-column gap-1.5">`;
            items.forEach(p => {
                const areaBadge = (p.areas && p.areas.length)
                    ? `<span class="badge rounded-pill bg-body-secondary text-muted border" style="font-size:0.65rem;">${escapeHtml(p.areas.join(', '))}</span>`
                    : '';
                const schedIcon = p.is_scheduled
                    ? `<i class="bi bi-check-circle-fill text-success flex-shrink-0" title="Bereits eingeplant"></i>`
                    : `<i class="bi bi-grip-vertical text-muted flex-shrink-0"></i>`;
                html += `<div class="bp-tt-pool-item p-2 rounded-3 border bg-body d-flex align-items-center justify-content-between gap-2 ${p.is_scheduled ? 'is-scheduled' : ''}"
                              draggable="true"
                              data-entry-id="${p.id}">
                            <div class="min-width-0">
                                <div class="fw-semibold small text-truncate">${escapeHtml(p.name)}</div>
                                ${areaBadge ? `<div class="mt-0.5">${areaBadge}</div>` : ''}
                            </div>
                            ${schedIcon}
                         </div>`;
            });
            html += `</div></div>`;
        });
        listEl.innerHTML = html;

        listEl.querySelectorAll('.bp-tt-pool-item').forEach(el => {
            el.addEventListener('dragstart', e => {
                dragPayload = { kind: 'pool', entryId: Number(el.dataset.entryId) };
                e.dataTransfer.effectAllowed = 'copyMove';
                e.dataTransfer.setData('text/plain', String(el.dataset.entryId));
                el.classList.add('opacity-50');
            });
            el.addEventListener('dragend', () => {
                el.classList.remove('opacity-50');
                dragPayload = null;
            });
        });
    }

    // -----------------------------------------------------------------
    // GRID RENDERING & DRAG-AND-DROP
    // -----------------------------------------------------------------
    function getPxPerHour() {
        return Math.round(76 * (zoomPct / 100));
    }

    function renderGrid() {
        const inner = document.getElementById('bpTtGridInner');
        if (!inner) return;
        const day = getActiveDay();
        const stages = getVisibleStages();
        const startHour = 0;
        const endHour = 24;
        const totalHours = 24;
        const pxPerHour = getPxPerHour();
        const gridHeight = totalHours * pxPerHour;
        const startMin = startHour * 60;

        if (stages.length === 0) {
            inner.innerHTML = `<div class="p-5 text-center text-muted w-100">Keine Stages vorhanden. Lege zuerst eine Stage an.</div>`;
            return;
        }

        const isInternalMode = (currentMode === 'internal');

        // Time Axis
        let axisHtml = `<div class="bp-tt-time-axis flex-shrink-0 border-end">
            <div class="bp-tt-col-header border-bottom"></div>
            ${isInternalMode ? '<div class="bp-tt-subcol-head border-bottom"></div>' : ''}
            <div class="position-relative" style="height:${gridHeight}px;">`;
        for (let h = startHour; h < endHour; h++) {
            const top = (h - startHour) * pxPerHour;
            const isFirst = (h === startHour);
            axisHtml += `<div class="bp-tt-hour-tick text-muted small ${isFirst ? 'is-first' : ''}" style="top:${top}px;">${String(h % 24).padStart(2, '0')}:00</div>`;
        }
        axisHtml += `</div></div>`;

        function renderSlotsHtml(slotList) {
            return slotList.map(sl => {
                const topPx = Math.max(0, ((sl.start_minute - startMin) / 60) * pxPerHour);
                const heightPx = Math.max(26, ((sl.end_minute - sl.start_minute) / 60) * pxPerHour);
                const isPlaceholder = sl.slot_type === 'artist' && !sl.entry_id;
                const displayTitle = sl.entry_name || sl.title || (isPlaceholder ? (appEl.dataset.i18nFreeLabel || 'Frei') : sl.slot_type);
                const subLabel = sl.entry_name && sl.title ? sl.title : (isPlaceholder ? (appEl.dataset.i18nPlaceholderLabel || 'Platzhalter') : '');
                const noteText = currentMode === 'internal'
                    ? (sl.internal_notes || sl.public_notes || '')
                    : (sl.public_notes || '');

                let cfHtml = '';
                if (sl.custom_values && state.customFields.length) {
                    const cfParts = [];
                    state.customFields.forEach(cf => {
                        if (currentMode === 'public' && cf.is_internal) return;
                        const val = sl.custom_values[cf.field_key];
                        if (val) cfParts.push(`${cf.label}: ${val}`);
                    });
                    if (cfParts.length) {
                        cfHtml = `<div class="bp-tt-slot-cf text-truncate">${escapeHtml(cfParts.join(' · '))}</div>`;
                    }
                }

                return `<div class="bp-tt-slot bp-tt-slot--${escapeHtml(sl.slot_type)} ${isPlaceholder ? 'is-placeholder' : ''} border rounded-3"
                             style="top:${topPx}px; height:${heightPx}px;"
                             draggable="true"
                             data-slot-id="${sl.id}"
                             data-is-placeholder="${isPlaceholder ? '1' : '0'}">
                    <div class="d-flex justify-content-between align-items-center gap-1">
                        <span class="bp-tt-slot-time">${escapeHtml(sl.time_range)}</span>
                        ${!sl.is_public ? '<i class="bi bi-lock-fill text-warning" style="font-size:0.68rem;" title="Nur intern"></i>' : ''}
                    </div>
                    <div class="bp-tt-slot-title fw-semibold text-truncate">${escapeHtml(displayTitle)}</div>
                    ${subLabel ? `<div class="bp-tt-slot-sub text-truncate">${escapeHtml(subLabel)}</div>` : ''}
                    ${noteText ? `<div class="bp-tt-slot-note text-truncate">${escapeHtml(noteText)}</div>` : ''}
                    ${cfHtml}
                </div>`;
            }).join('');
        }

        // Stage Columns
        const q = searchQuery.trim().toLowerCase();
        let colsHtml = '';
        stages.forEach(st => {
            const stageSlots = state.slots.filter(sl =>
                sl.day_id === day.id &&
                sl.stage_id === st.id &&
                isSlotVisibleInMode(sl) &&
                (!q || (sl.entry_name || '').toLowerCase().includes(q) || (sl.title || '').toLowerCase().includes(q))
            );

            let linesHtml = '';
            for (let h = startHour; h < endHour; h++) {
                const top = (h - startHour) * pxPerHour;
                linesHtml += `<div class="bp-tt-hour-line" style="top:${top}px; height:${pxPerHour}px;"></div>`;
            }

            if (isInternalMode) {
                const publicSlots = stageSlots.filter(sl => Boolean(sl.is_public) && sl.slot_type !== 'changeover' && sl.slot_type !== 'soundcheck');
                const internalSlots = stageSlots.filter(sl => !sl.is_public || sl.slot_type === 'changeover' || sl.slot_type === 'soundcheck');
                colsHtml += `<div class="bp-tt-stage-col is-internal-2col flex-grow-1 border-end" data-stage-id="${st.id}">
                    <div class="bp-tt-col-header border-bottom px-3 py-2 d-flex align-items-center justify-content-between">
                        <div class="d-flex align-items-center gap-2 min-width-0">
                            ${(st.color && st.color.startsWith('#')) ? `<span class="bp-stage-dot" style="background-color:${escapeHtml(st.color)};"></span>` : `<span class="bp-stage-dot bg-${escapeHtml(st.color || 'primary')}"></span>`}
                            <span class="fw-bold text-truncate">${escapeHtml(st.name)}</span>
                            <span class="badge rounded-pill bg-body-secondary text-muted border">${stageSlots.length}</span>
                        </div>
                        <div class="d-flex align-items-center gap-1">
                            <button type="button" class="btn btn-xs mod-pill-btn mod-pill-btn--outline bp-tt-col-add-btn" data-stage-id="${st.id}" data-is-public="1" title="Öffentlichen Slot anlegen">
                                <i class="bi bi-plus-lg"></i>
                            </button>
                            <button type="button" class="btn btn-xs mod-pill-btn mod-pill-btn--outline bp-tt-col-add-btn" data-stage-id="${st.id}" data-is-public="0" title="Interne Stage-Anweisung / Umbau anlegen">
                                <i class="bi bi-lock"></i>
                            </button>
                        </div>
                    </div>
                    <div class="bp-tt-subcols d-flex">
                        <div class="bp-tt-subcol flex-grow-1 w-50 border-end">
                            <div class="bp-tt-subcol-head border-bottom px-2 d-flex align-items-center gap-1">
                                <i class="bi bi-globe2 text-primary"></i><span>Öffentlich</span>
                            </div>
                            <div class="bp-tt-col-body position-relative" style="height:${gridHeight}px;" data-stage-id="${st.id}" data-subcol-public="1">
                                ${linesHtml}
                                ${renderSlotsHtml(publicSlots)}
                            </div>
                        </div>
                        <div class="bp-tt-subcol flex-grow-1 w-50">
                            <div class="bp-tt-subcol-head border-bottom px-2 d-flex align-items-center gap-1">
                                <i class="bi bi-lock text-warning"></i><span>Intern / Anweisungen</span>
                            </div>
                            <div class="bp-tt-col-body position-relative" style="height:${gridHeight}px;" data-stage-id="${st.id}" data-subcol-public="0">
                                ${linesHtml}
                                ${renderSlotsHtml(internalSlots)}
                            </div>
                        </div>
                    </div>
                </div>`;
            } else {
                colsHtml += `<div class="bp-tt-stage-col flex-grow-1 border-end" data-stage-id="${st.id}">
                    <div class="bp-tt-col-header border-bottom px-3 py-2 d-flex align-items-center justify-content-between">
                        <div class="d-flex align-items-center gap-2 min-width-0">
                            ${(st.color && st.color.startsWith('#')) ? `<span class="bp-stage-dot" style="background-color:${escapeHtml(st.color)};"></span>` : `<span class="bp-stage-dot bg-${escapeHtml(st.color || 'primary')}"></span>`}
                            <span class="fw-bold text-truncate">${escapeHtml(st.name)}</span>
                            <span class="badge rounded-pill bg-body-secondary text-muted border">${stageSlots.length}</span>
                        </div>
                        <button type="button" class="btn btn-xs mod-pill-btn mod-pill-btn--outline bp-tt-col-add-btn" data-stage-id="${st.id}" data-is-public="1" title="Slot auf dieser Stage anlegen">
                            <i class="bi bi-plus-lg"></i>
                        </button>
                    </div>
                    <div class="bp-tt-col-body position-relative" style="height:${gridHeight}px;" data-stage-id="${st.id}" data-subcol-public="1">
                        ${linesHtml}
                        ${renderSlotsHtml(stageSlots)}
                    </div>
                </div>`;
            }
        });

        inner.innerHTML = axisHtml + colsHtml;

        // Wire slot click + drag + drop
        inner.querySelectorAll('.bp-tt-col-add-btn').forEach(btn => {
            const isPub = btn.dataset.isPublic !== '0';
            btn.addEventListener('click', () => openSlotModal({
                stageId: Number(btn.dataset.stageId),
                isPublic: isPub,
                slotType: isPub ? 'artist' : 'custom',
            }));
        });

        inner.querySelectorAll('.bp-tt-slot').forEach(slotEl => {
            const slotId = Number(slotEl.dataset.slotId);
            slotEl.addEventListener('click', e => {
                e.stopPropagation();
                const sl = state.slots.find(s => s.id === slotId);
                if (sl) handleSlotClick(sl);
            });
            slotEl.addEventListener('dragstart', e => {
                dragPayload = { kind: 'slot', slotId };
                e.dataTransfer.effectAllowed = 'move';
                e.dataTransfer.setData('text/plain', String(slotId));
                slotEl.classList.add('opacity-50');
            });
            slotEl.addEventListener('dragend', () => {
                slotEl.classList.remove('opacity-50');
                dragPayload = null;
            });
            slotEl.addEventListener('dragover', e => {
                if (dragPayload && dragPayload.kind === 'pool') {
                    e.preventDefault();
                    e.stopPropagation();
                    slotEl.classList.add('bp-tt-drop-hover');
                }
            });
            slotEl.addEventListener('dragleave', () => slotEl.classList.remove('bp-tt-drop-hover'));
            slotEl.addEventListener('drop', async e => {
                slotEl.classList.remove('bp-tt-drop-hover');
                if (!dragPayload || dragPayload.kind !== 'pool') return;
                e.preventDefault();
                e.stopPropagation();
                await assignEntryToSlot(slotId, dragPayload.entryId);
            });
        });

        inner.querySelectorAll('.bp-tt-col-body').forEach(bodyEl => {
            const stageId = Number(bodyEl.dataset.stageId);
            const isPubSubcol = bodyEl.dataset.subcolPublic !== '0';
            bodyEl.addEventListener('dragover', e => {
                if (!dragPayload) return;
                e.preventDefault();
                bodyEl.classList.add('bp-tt-col-drop-hover');
            });
            bodyEl.addEventListener('dragleave', () => bodyEl.classList.remove('bp-tt-col-drop-hover'));
            bodyEl.addEventListener('drop', async e => {
                bodyEl.classList.remove('bp-tt-col-drop-hover');
                if (!dragPayload) return;
                e.preventDefault();
                const rect = bodyEl.getBoundingClientRect();
                const offsetY = Math.max(0, e.clientY - rect.top);
                const rawMin = startMin + (offsetY / pxPerHour) * 60;
                const snappedStart = Math.round(rawMin / 15) * 15;

                if (dragPayload.kind === 'pool') {
                    await createSlotFromPoolDrop(day.id, stageId, dragPayload.entryId, snappedStart, isPubSubcol);
                } else if (dragPayload.kind === 'slot') {
                    await moveSlot(dragPayload.slotId, day.id, stageId, snappedStart, isPubSubcol);
                }
            });
        });
    }

    // -----------------------------------------------------------------
    // LIST VIEW RENDERING
    // -----------------------------------------------------------------
    function renderList() {
        const tbody = document.getElementById('bpTtListBody');
        if (!tbody) return;
        const day = getActiveDay();
        const visibleStageIds = new Set(getVisibleStages().map(s => s.id));
        const stageMap = new Map(state.stages.map(s => [s.id, s]));
        const q = searchQuery.trim().toLowerCase();

        const rows = state.slots
            .filter(sl =>
                sl.day_id === day.id &&
                visibleStageIds.has(sl.stage_id) &&
                isSlotVisibleInMode(sl) &&
                (!q || (sl.entry_name || '').toLowerCase().includes(q) || (sl.title || '').toLowerCase().includes(q))
            )
            .sort((a, b) => a.start_minute - b.start_minute || a.stage_id - b.stage_id);

        if (rows.length === 0) {
            tbody.innerHTML = `<tr><td colspan="6" class="text-center text-muted py-4">Keine Einträge für diesen Tag/Filter.</td></tr>`;
            return;
        }

        tbody.innerHTML = rows.map(sl => {
            const st = stageMap.get(sl.stage_id);
            const title = sl.entry_name || sl.title || 'Frei / Platzhalter';
            const notes = currentMode === 'internal'
                ? [sl.public_notes, sl.internal_notes ? `Intern: ${sl.internal_notes}` : ''].filter(Boolean).join(' · ')
                : (sl.public_notes || '');
            return `<tr data-slot-id="${sl.id}">
                <td class="fw-semibold text-nowrap">${escapeHtml(sl.time_range)}</td>
                <td><span class="badge rounded-pill bg-${escapeHtml(st?.color || 'primary')}-subtle text-body border">${escapeHtml(st?.name || '')}</span></td>
                <td><span class="badge rounded-pill bg-body-secondary text-body border">${escapeHtml(sl.slot_type)}</span></td>
                <td class="fw-semibold">${escapeHtml(title)}</td>
                <td class="small text-muted">${escapeHtml(notes || '—')}</td>
                <td class="text-end">
                    <button type="button" class="btn btn-xs mod-pill-btn mod-pill-btn--outline bp-tt-list-edit" data-slot-id="${sl.id}">
                        <i class="bi bi-pencil"></i>
                    </button>
                </td>
            </tr>`;
        }).join('');

        tbody.querySelectorAll('.bp-tt-list-edit').forEach(btn => {
            btn.addEventListener('click', () => {
                const sl = state.slots.find(s => s.id === Number(btn.dataset.slotId));
                if (sl) handleSlotClick(sl);
            });
        });
    }

    function renderAll() {
        refreshScheduledFlags();
        renderPool();
        renderGrid();
        renderList();
        updatePdfLinks();
    }

    // -----------------------------------------------------------------
    // API ACTIONS (DND & CRUD)
    // -----------------------------------------------------------------
    async function assignEntryToSlot(slotId, entryId) {
        try {
            const resp = await fetch(`/booking-personal/api/event/${eventId}/timetable/slot/${slotId}/update`, {
                method: 'POST',
                headers: getHeaders(),
                body: JSON.stringify({ entry_id: entryId, slot_type: 'artist' }),
            });
            const data = await resp.json();
            if (data.success) {
                const idx = state.slots.findIndex(s => s.id === slotId);
                if (idx >= 0) state.slots[idx] = data.slot;
                setStatus(appEl.dataset.i18nSaved || 'Gespeichert');
                renderAll();
            } else {
                setStatus(data.error || 'Fehler', true);
            }
        } catch (err) {
            console.error(err);
            setStatus('Netzwerkfehler', true);
        }
    }

    async function createSlotFromPoolDrop(dayId, stageId, entryId, startMinute, isPublic = true) {
        try {
            const resp = await fetch(`/booking-personal/api/event/${eventId}/timetable/slots`, {
                method: 'POST',
                headers: getHeaders(),
                body: JSON.stringify({
                    day_id: dayId,
                    stage_id: stageId,
                    entry_id: entryId,
                    slot_type: 'artist',
                    start_minute: startMinute,
                    end_minute: startMinute + 60,
                    is_public: isPublic,
                }),
            });
            const data = await resp.json();
            if (data.success) {
                state.slots.push(data.slot);
                setStatus(appEl.dataset.i18nSaved || 'Gespeichert');
                renderAll();
            } else {
                setStatus(data.error || 'Fehler', true);
            }
        } catch (err) {
            console.error(err);
            setStatus('Netzwerkfehler', true);
        }
    }

    async function moveSlot(slotId, dayId, stageId, newStartMinute, isPublic = undefined) {
        const existing = state.slots.find(s => s.id === slotId);
        if (!existing) return;
        const duration = Math.max(15, existing.end_minute - existing.start_minute);
        try {
            const body = {
                day_id: dayId,
                stage_id: stageId,
                start_minute: newStartMinute,
                end_minute: newStartMinute + duration,
            };
            if (isPublic !== undefined && currentMode === 'internal') {
                body.is_public = isPublic;
            }
            const resp = await fetch(`/booking-personal/api/event/${eventId}/timetable/slot/${slotId}/update`, {
                method: 'POST',
                headers: getHeaders(),
                body: JSON.stringify(body),
            });
            const data = await resp.json();
            if (data.success) {
                const idx = state.slots.findIndex(s => s.id === slotId);
                if (idx >= 0) state.slots[idx] = data.slot;
                setStatus(appEl.dataset.i18nSaved || 'Gespeichert');
                renderAll();
            } else {
                setStatus(data.error || 'Fehler', true);
            }
        } catch (err) {
            console.error(err);
            setStatus('Netzwerkfehler', true);
        }
    }

    // -----------------------------------------------------------------
    // ACT OVERVIEW MODAL (beim Öffnen eines Acts im Timetable)
    // -----------------------------------------------------------------
    const overviewModalEl = document.getElementById('bpTtActOverviewModal');
    const overviewModal = overviewModalEl ? new bootstrap.Modal(overviewModalEl) : null;
    let currentOverviewSlot = null;

    function handleSlotClick(sl) {
        if (sl && sl.entry_id && overviewModal) {
            openActOverviewModal(sl);
        } else {
            openSlotModal({ slot: sl });
        }
    }

    function renderOverviewFieldValue(field, rawVal, fileNames) {
        if (rawVal === null || rawVal === undefined || rawVal === '' || rawVal === '-') {
            return '<span class="text-muted">—</span>';
        }
        if (field.field_type === 'file_upload' || field.field_type === 'image_upload') {
            const items = Array.isArray(rawVal) ? rawVal : [rawVal];
            const valid = items.filter(Boolean);
            if (!valid.length) return '<span class="text-muted">—</span>';
            return `<div class="d-flex flex-wrap gap-1.5">${valid.map(url => {
                const name = (fileNames && fileNames[url]) || String(url).split('/').pop() || 'Datei';
                return `<a href="${escapeHtml(url)}" target="_blank" class="badge rounded-pill bg-body-secondary text-body border text-decoration-none px-2.5 py-1">
                    <i class="bi bi-paperclip me-1"></i>${escapeHtml(name)}
                </a>`;
            }).join('')}</div>`;
        }
        if (Array.isArray(rawVal)) {
            return escapeHtml(rawVal.join(', '));
        }
        return escapeHtml(String(rawVal)).replace(/\n/g, '<br>');
    }

    function renderOverviewSection(title, iconClass, rowsHtml) {
        if (!rowsHtml) return '';
        return `<div class="mb-3">
            <h6 class="fw-semibold small text-uppercase text-muted mb-2 d-flex align-items-center gap-1.5" style="letter-spacing:0.04em;">
                <i class="bi ${iconClass}"></i><span>${escapeHtml(title)}</span>
            </h6>
            <div class="rounded-4 border bg-body-tertiary p-3 d-flex flex-column gap-2">
                ${rowsHtml}
            </div>
        </div>`;
    }

    async function openActOverviewModal(sl) {
        if (!overviewModal || !sl || !sl.entry_id) return;
        currentOverviewSlot = sl;
        const st = state.stages.find(s => s.id === sl.stage_id);
        const day = state.days.find(d => d.id === sl.day_id);

        document.getElementById('bpTtActOverviewTitle').textContent = sl.entry_name || sl.title || 'Act-Übersicht';
        document.getElementById('bpTtActOverviewSubtitle').textContent = [
            day ? day.label : '',
            sl.time_range || '',
            st ? st.name : ''
        ].filter(Boolean).join(' · ');

        const profileLink = document.getElementById('bpTtOverviewFullProfileLink');
        if (profileLink) {
            profileLink.href = `/booking-personal/event/${eventId}/act/${sl.entry_id}`;
        }

        const bodyEl = document.getElementById('bpTtActOverviewBody');
        bodyEl.innerHTML = `<div class="text-center py-4"><span class="spinner-border text-primary"></span></div>`;
        overviewModal.show();

        try {
            const resp = await fetch(`/booking-personal/api/entry/${sl.entry_id}`);
            const data = await resp.json();
            if (!data.success) {
                bodyEl.innerHTML = `<div class="text-danger small">Fehler beim Laden der Act-Details.</div>`;
                return;
            }

            const entry = data.entry || {};
            const customData = entry.custom_data || {};
            const fields = data.fields || [];
            const fileNames = data.file_names || {};

            // 1. Timetable & Stage Infos
            let stageSlotRows = `
                <div class="row g-2 small">
                    <div class="col-sm-4 text-muted">Stage & Zeit</div>
                    <div class="col-sm-8 fw-medium">${escapeHtml(st ? st.name : '—')} · ${escapeHtml(sl.time_range || '—')}</div>
                </div>`;
            if (sl.public_notes) {
                stageSlotRows += `<div class="row g-2 small">
                    <div class="col-sm-4 text-muted">Öffentliche Hinweise</div>
                    <div class="col-sm-8">${escapeHtml(sl.public_notes)}</div>
                </div>`;
            }
            if (sl.internal_notes) {
                stageSlotRows += `<div class="row g-2 small">
                    <div class="col-sm-4 text-muted"><i class="bi bi-lock text-warning me-1"></i>Interne Notizen</div>
                    <div class="col-sm-8">${escapeHtml(sl.internal_notes)}</div>
                </div>`;
            }
            if (st && st.notes) {
                stageSlotRows += `<div class="row g-2 small">
                    <div class="col-sm-4 text-muted">Stage-Anweisungen</div>
                    <div class="col-sm-8">${escapeHtml(st.notes)}</div>
                </div>`;
            }
            if (sl.custom_values && state.customFields.length) {
                state.customFields.forEach(cf => {
                    const val = sl.custom_values[cf.field_key];
                    if (val) {
                        stageSlotRows += `<div class="row g-2 small">
                            <div class="col-sm-4 text-muted">${escapeHtml(cf.label)}</div>
                            <div class="col-sm-8">${escapeHtml(val)}</div>
                        </div>`;
                    }
                });
            }

            // 2. Riders & Technik + Hospitality & Logistik + Stage/Stammdaten
            const skipTypes = new Set(['form_link', 'action_accept']);
            const riderFields = [];
            const hospitalityFields = [];
            const stageBaseFields = [];

            fields.forEach(f => {
                if (skipTypes.has(f.field_type)) return;
                const cat = (f.category || '').toLowerCase();
                const key = (f.field_key || '').toLowerCase();
                if (cat.includes('technik') || cat.includes('presse') || key.includes('rider') || key.includes('tech')) {
                    riderFields.push(f);
                } else if (cat.includes('hospitality') || cat.includes('logistik') || key.includes('hotel') || key.includes('travel') || key.includes('getraenk') || key.includes('catering') || key.includes('gaeste')) {
                    hospitalityFields.push(f);
                } else if (cat.includes('stamm') || key === 'bereich' || key === 'status_booking' || key === 'kommentar_team' || key === 'contact_name') {
                    stageBaseFields.push(f);
                }
            });

            function buildRows(fieldList) {
                return fieldList
                    .filter(f => {
                        const v = customData[f.field_key];
                        return v !== null && v !== undefined && v !== '' && v !== '-' && !(Array.isArray(v) && v.length === 0);
                    })
                    .map(f => `<div class="row g-2 small">
                        <div class="col-sm-4 text-muted">${escapeHtml(f.label)}</div>
                        <div class="col-sm-8">${renderOverviewFieldValue(f, customData[f.field_key], fileNames)}</div>
                    </div>`).join('');
            }

            const ridersHtml = buildRows(riderFields) || '<div class="small text-muted">Keine Rider- oder Technik-Angaben hinterlegt.</div>';
            const hospHtml = buildRows(hospitalityFields) || '<div class="small text-muted">Keine Hospitality-Angaben hinterlegt.</div>';
            const baseHtml = buildRows(stageBaseFields);

            bodyEl.innerHTML =
                renderOverviewSection('Stage & Timetable', 'bi-calendar3-week', stageSlotRows) +
                renderOverviewSection('Riders & Technik', 'bi-speaker', ridersHtml) +
                renderOverviewSection('Hospitality & Logistik', 'bi-cup-straw', hospHtml) +
                renderOverviewSection('Veranstaltungs- & Stage-Daten', 'bi-info-circle', baseHtml);
        } catch (err) {
            console.error(err);
            bodyEl.innerHTML = `<div class="text-danger small">Netzwerkfehler beim Laden der Übersicht.</div>`;
        }
    }

    document.getElementById('bpTtOverviewEditBtn')?.addEventListener('click', () => {
        if (!currentOverviewSlot) return;
        const slotToEdit = currentOverviewSlot;
        overviewModal?.hide();
        openSlotModal({ slot: slotToEdit });
    });

    // -----------------------------------------------------------------
    // SLOT MODAL
    // -----------------------------------------------------------------
    const slotModalEl = document.getElementById('bpTtSlotModal');
    const slotModal = slotModalEl ? new bootstrap.Modal(slotModalEl) : null;

    function renderSlotCustomFieldsInputs(values = {}) {
        const wrap = document.getElementById('bpTtSlotCustomFieldsWrap');
        if (!wrap) return;
        if (!state.customFields.length) {
            wrap.innerHTML = '';
            return;
        }
        wrap.innerHTML = `<div class="row g-2 p-2.5 rounded-4 border bg-body-tertiary">
            <div class="col-12 small fw-bold text-muted">Freifelder</div>
            ${state.customFields.map(cf => `
                <div class="col-md-6">
                    <label class="form-label small fw-semibold mb-1">${escapeHtml(cf.label)} ${cf.is_internal ? '<i class="bi bi-lock text-warning"></i>' : ''}</label>
                    <input type="text" class="form-control form-control-sm mod-pill-input rounded-pill px-3 bp-tt-cf-input"
                           data-cf-key="${escapeHtml(cf.field_key)}"
                           value="${escapeHtml(values[cf.field_key] || '')}">
                </div>
            `).join('')}
        </div>`;
    }

    function setPillSelectValue(id, val) {
        const el = document.getElementById(id);
        if (!el) return;
        const strVal = String(val ?? '');
        if (strVal && !Array.from(el.options).some(o => o.value === strVal)) {
            const opt = document.createElement('option');
            opt.value = strVal;
            opt.textContent = strVal;
            el.appendChild(opt);
        }
        el.value = strVal;
        el.dispatchEvent(new Event('change', { bubbles: true }));
    }

    function setPillDateTimeValue(id, val) {
        const el = document.getElementById(id);
        if (!el) return;
        const strVal = String(val ?? '');
        const wrap = el.closest('.mod-pill-datetime');
        if (wrap && wrap._pillDtApi) {
            wrap._pillDtApi.setValue(strVal);
        } else {
            el.value = strVal;
            el.dispatchEvent(new Event('change', { bubbles: true }));
        }
    }

    function openSlotModal(opts = {}) {
        if (!slotModal) return;
        const sl = opts.slot || null;
        document.getElementById('bpTtSlotId').value = sl ? String(sl.id) : '';
        setPillSelectValue('bpTtSlotStage', sl ? sl.stage_id : (opts.stageId || selectedStageId || state.stages[0]?.id || ''));
        setPillSelectValue('bpTtSlotDay', sl ? sl.day_id : activeDayId);
        setPillDateTimeValue('bpTtSlotStart', sl ? sl.start_time : '14:00');
        setPillDateTimeValue('bpTtSlotEnd', sl ? sl.end_time : '15:00');
        setPillSelectValue('bpTtSlotType', sl ? sl.slot_type : (opts.slotType || 'artist'));
        setPillSelectValue('bpTtSlotEntry', sl && sl.entry_id ? sl.entry_id : '');
        document.getElementById('bpTtSlotTitle').value = sl ? (sl.title || '') : '';
        document.getElementById('bpTtSlotPublicNotes').value = sl ? (sl.public_notes || '') : '';
        document.getElementById('bpTtSlotInternalNotes').value = sl ? (sl.internal_notes || '') : '';
        document.getElementById('bpTtSlotIsPublic').checked = sl ? Boolean(sl.is_public) : (opts.isPublic !== undefined ? Boolean(opts.isPublic) : true);
        renderSlotCustomFieldsInputs(sl ? (sl.custom_values || {}) : {});
        if (window.InventoryPillSelect) {
            window.InventoryPillSelect.enhanceAll(slotModalEl);
        }

        const delBtn = document.getElementById('bpTtSlotDeleteBtn');
        if (delBtn) delBtn.classList.toggle('d-none', !sl);
        slotModal.show();
    }

    document.getElementById('bpTtSlotSaveBtn')?.addEventListener('click', async () => {
        const slotId = document.getElementById('bpTtSlotId').value;
        const customValues = {};
        document.querySelectorAll('.bp-tt-cf-input').forEach(inp => {
            customValues[inp.dataset.cfKey] = inp.value.trim();
        });
        const payload = {
            stage_id: Number(document.getElementById('bpTtSlotStage').value),
            day_id: Number(document.getElementById('bpTtSlotDay').value),
            start_time: document.getElementById('bpTtSlotStart').value,
            end_time: document.getElementById('bpTtSlotEnd').value,
            slot_type: document.getElementById('bpTtSlotType').value,
            entry_id: document.getElementById('bpTtSlotEntry').value ? Number(document.getElementById('bpTtSlotEntry').value) : null,
            title: document.getElementById('bpTtSlotTitle').value.trim(),
            public_notes: document.getElementById('bpTtSlotPublicNotes').value.trim(),
            internal_notes: document.getElementById('bpTtSlotInternalNotes').value.trim(),
            is_public: document.getElementById('bpTtSlotIsPublic').checked,
            custom_values: customValues,
        };
        const url = slotId
            ? `/booking-personal/api/event/${eventId}/timetable/slot/${slotId}/update`
            : `/booking-personal/api/event/${eventId}/timetable/slots`;
        const resp = await fetch(url, { method: 'POST', headers: getHeaders(), body: JSON.stringify(payload) });
        const data = await resp.json();
        if (data.success) {
            if (slotId) {
                const idx = state.slots.findIndex(s => s.id === Number(slotId));
                if (idx >= 0) state.slots[idx] = data.slot;
            } else {
                state.slots.push(data.slot);
            }
            slotModal.hide();
            setStatus(appEl.dataset.i18nSaved || 'Gespeichert');
            renderAll();
        } else {
            alert(data.error || 'Fehler beim Speichern.');
        }
    });

    document.getElementById('bpTtSlotDeleteBtn')?.addEventListener('click', async () => {
        const slotId = Number(document.getElementById('bpTtSlotId').value);
        if (!slotId) return;
        const resp = await fetch(`/booking-personal/api/event/${eventId}/timetable/slot/${slotId}/delete`, {
            method: 'POST',
            headers: getHeaders(),
        });
        const data = await resp.json();
        if (data.success) {
            state.slots = state.slots.filter(s => s.id !== slotId);
            slotModal.hide();
            setStatus(appEl.dataset.i18nSaved || 'Gelöscht');
            renderAll();
        }
    });

    // -----------------------------------------------------------------
    // CUSTOM FIELDS MODAL (FREIFELDER)
    // -----------------------------------------------------------------
    function renderCustomFieldsModalList() {
        const list = document.getElementById('bpTtCustomFieldsList');
        if (!list) return;
        if (!state.customFields.length) {
            list.innerHTML = `<div class="text-muted small">Noch keine Freifelder definiert.</div>`;
            return;
        }
        list.innerHTML = state.customFields.map(cf => `
            <div class="d-flex align-items-center justify-content-between p-2 rounded-3 border bg-body-tertiary">
                <span class="small fw-semibold">${escapeHtml(cf.label)} ${cf.is_internal ? '<span class="badge bg-warning-subtle text-warning border ms-1">Intern</span>' : ''}</span>
                <button type="button" class="btn btn-xs mod-pill-btn mod-pill-btn--outline-danger bp-tt-cf-del" data-cf-id="${cf.id}">
                    <i class="bi bi-trash"></i>
                </button>
            </div>
        `).join('');
        list.querySelectorAll('.bp-tt-cf-del').forEach(btn => {
            btn.addEventListener('click', async () => {
                const cfId = Number(btn.dataset.cfId);
                const resp = await fetch(`/booking-personal/api/event/${eventId}/timetable/custom-field/${cfId}/delete`, {
                    method: 'POST',
                    headers: getHeaders(),
                });
                const data = await resp.json();
                if (data.success) {
                    state.customFields = state.customFields.filter(c => c.id !== cfId);
                    renderCustomFieldsModalList();
                    renderAll();
                }
            });
        });
    }

    document.getElementById('bpTtAddCfBtn')?.addEventListener('click', async () => {
        const lblEl = document.getElementById('bpTtNewCfLabel');
        const intEl = document.getElementById('bpTtNewCfInternal');
        const label = (lblEl?.value || '').trim();
        if (!label) return;
        const resp = await fetch(`/booking-personal/api/event/${eventId}/timetable/custom-fields`, {
            method: 'POST',
            headers: getHeaders(),
            body: JSON.stringify({ label, is_internal: Boolean(intEl?.checked) }),
        });
        const data = await resp.json();
        if (data.success) {
            state.customFields.push(data.custom_field);
            lblEl.value = '';
            renderCustomFieldsModalList();
            renderAll();
        }
    });

    // -----------------------------------------------------------------
    // DAY MODAL
    // -----------------------------------------------------------------
    document.getElementById('bpTtDaySaveBtn')?.addEventListener('click', async () => {
        const label = document.getElementById('bpTtDayLabelInput')?.value.trim();
        const dayDate = document.getElementById('bpTtDayDateInput')?.value || null;
        const startHour = Number(document.getElementById('bpTtDayStartHour')?.value ?? 0);
        const endHour = Number(document.getElementById('bpTtDayEndHour')?.value ?? 24);
        if (!label) return;
        const resp = await fetch(`/booking-personal/api/event/${eventId}/timetable/days`, {
            method: 'POST',
            headers: getHeaders(),
            body: JSON.stringify({ label, day_date: dayDate, start_hour: startHour, end_hour: endHour }),
        });
        const data = await resp.json();
        if (data.success) {
            window.location.href = `/booking-personal/event/${eventId}/timetable?day_id=${data.day.id}`;
        }
    });

    // -----------------------------------------------------------------
    // TOOLBAR CONTROLS
    // -----------------------------------------------------------------
    document.getElementById('bpTtAddSlotBtn')?.addEventListener('click', () => openSlotModal());
    document.getElementById('bpTtMobileAddSlotBtn')?.addEventListener('click', () => openSlotModal());
    document.getElementById('bpTtPoolNewPlaceholderBtn')?.addEventListener('click', () => openSlotModal({ slotType: 'custom' }));

    document.getElementById('bpTtPoolToggleBtn')?.addEventListener('click', function () {
        const pool = document.getElementById('bpTtPoolPanel');
        if (!pool) return;
        const hidden = pool.classList.toggle('d-none');
        this.classList.toggle('active', !hidden);
        this.setAttribute('aria-pressed', String(!hidden));
    });

    document.getElementById('bpTtSidebarToggleBtn')?.addEventListener('click', function () {
        const shell = document.querySelector('.booking-personal-shell');
        if (!shell) return;
        const collapsed = shell.classList.toggle('bp-sidebar-collapsed');
        const sidebar = shell.querySelector('.mod-sidebar');
        if (sidebar) {
            sidebar.classList.toggle('d-lg-flex', !collapsed);
            sidebar.classList.toggle('d-lg-none', collapsed);
        }
        const titleEl = document.getElementById('bpTtCollapsedEventTitle');
        if (titleEl) {
            titleEl.classList.toggle('d-none', !collapsed);
            titleEl.classList.toggle('d-flex', collapsed);
        }
        this.classList.toggle('active', collapsed);
        this.setAttribute('aria-pressed', String(collapsed));
    });

    document.querySelectorAll('[data-tt-view]').forEach(btn => {
        btn.addEventListener('click', () => {
            currentView = btn.dataset.ttView;
            document.querySelectorAll('[data-tt-view]').forEach(b => b.classList.toggle('active', b === btn));
            document.getElementById('bpTtGridView')?.classList.toggle('d-none', currentView !== 'grid');
            document.getElementById('bpTtListView')?.classList.toggle('d-none', currentView !== 'list');
        });
    });

    document.querySelectorAll('[data-tt-mode]').forEach(btn => {
        btn.addEventListener('click', () => {
            currentMode = btn.dataset.ttMode;
            document.querySelectorAll('[data-tt-mode]').forEach(b => b.classList.toggle('active', b === btn));
            renderAll();
        });
    });

    document.getElementById('bpTtStageFilter')?.addEventListener('change', function () {
        selectedStageId = this.value ? Number(this.value) : null;
        renderAll();
    });

    document.querySelectorAll('.bp-tt-day-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            activeDayId = Number(btn.dataset.dayId);
            document.querySelectorAll('.bp-tt-day-btn').forEach(b => {
                const act = b === btn;
                b.classList.toggle('mod-pill-btn--accent', act);
                b.classList.toggle('active', act);
                b.classList.toggle('mod-pill-btn--outline', !act);
            });
            renderAll();
        });
    });

    document.getElementById('bpTtZoomOutBtn')?.addEventListener('click', () => {
        zoomPct = Math.max(60, zoomPct - 15);
        document.getElementById('bpTtZoomLabel').textContent = `${zoomPct}%`;
        renderGrid();
    });
    document.getElementById('bpTtZoomInBtn')?.addEventListener('click', () => {
        zoomPct = Math.min(160, zoomPct + 15);
        document.getElementById('bpTtZoomLabel').textContent = `${zoomPct}%`;
        renderGrid();
    });

    const navSearch = document.getElementById('bpTtNavSearchInput');
    const poolSearch = document.getElementById('bpTtPoolSearch');
    function syncSearch(val) {
        searchQuery = val || '';
        if (navSearch && navSearch.value !== searchQuery) navSearch.value = searchQuery;
        if (poolSearch && poolSearch.value !== searchQuery) poolSearch.value = searchQuery;
        renderAll();
    }
    navSearch?.addEventListener('input', e => syncSearch(e.target.value));
    poolSearch?.addEventListener('input', e => syncSearch(e.target.value));

    if (window.InventoryPillSelect) {
        window.InventoryPillSelect.enhanceAll(document);
    }
    if (window.enhancePillDateTimeInputs) {
        window.enhancePillDateTimeInputs(document);
    }

    renderCustomFieldsModalList();
    renderAll();
});
