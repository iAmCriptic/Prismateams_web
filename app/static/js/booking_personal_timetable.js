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
        const allVisibleStages = getVisibleStages();
        const stages = allVisibleStages.filter(s => {
            const cfg = s.schedule_hours && s.schedule_hours[String(day.id)];
            return !(cfg && cfg.active === false);
        });

        if (allVisibleStages.length === 0) {
            inner.innerHTML = `<div class="p-5 text-center text-muted w-100">Keine Stages vorhanden. Lege zuerst eine Stage an.</div>`;
            return;
        }
        if (stages.length === 0) {
            inner.innerHTML = `<div class="p-5 text-center text-muted w-100">Keine Stage wird an diesem Tag bespielt. Lege unter „Stages verwalten“ Spielzeiten fest.</div>`;
            return;
        }

        let startHour = Number(day.start_hour ?? 0);
        let endHour = Number(day.end_hour ?? 24);
        const activeCfgs = stages
            .map(s => s.schedule_hours && s.schedule_hours[String(day.id)])
            .filter(c => c && c.active !== false);
        if (stages.length === 1 && activeCfgs.length === 1) {
            startHour = Number(activeCfgs[0].start_hour ?? startHour);
            endHour = Number(activeCfgs[0].end_hour ?? endHour);
        } else if (stages.length > 1 && activeCfgs.length === stages.length) {
            startHour = Math.min(...activeCfgs.map(c => Number(c.start_hour ?? 0)));
            endHour = Math.max(...activeCfgs.map(c => Number(c.end_hour ?? 24)));
        }
        if (endHour <= startHour) endHour = 24;
        const totalHours = Math.max(1, endHour - startHour);
        const pxPerHour = getPxPerHour();
        const gridHeight = totalHours * pxPerHour;
        const startMin = startHour * 60;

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

        function parseStageTimeToMin(timeStr, fallbackHour) {
            if (timeStr && /^\d{1,2}:\d{2}$/.test(timeStr)) {
                const [hh, mm] = timeStr.split(':').map(Number);
                if (hh === 23 && mm === 59) return 24 * 60;
                return hh * 60 + mm;
            }
            return Number(fallbackHour) * 60;
        }

        function renderSlotsHtml(slotList, stStartMin, stEndMin) {
            return slotList.map(sl => {
                const topPx = Math.max(0, ((sl.start_minute - startMin) / 60) * pxPerHour);
                const heightPx = Math.max(26, ((sl.end_minute - sl.start_minute) / 60) * pxPerHour);
                const isOffHours = (stStartMin !== undefined && stEndMin !== undefined)
                    && (sl.start_minute < stStartMin || sl.end_minute > stEndMin);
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

                const hasCustomColor = Boolean(sl.color && sl.color.startsWith('#'));
                const customStyle = hasCustomColor ? `--bp-slot-color:${escapeHtml(sl.color)};` : '';
                return `<div class="bp-tt-slot bp-tt-slot--${escapeHtml(sl.slot_type)} ${isPlaceholder ? 'is-placeholder' : ''} ${hasCustomColor ? 'has-custom-color' : ''} ${isOffHours ? 'is-offhours' : ''} border rounded-3"
                             style="top:${topPx}px; height:${heightPx}px; ${customStyle}"
                             draggable="true"
                             data-slot-id="${sl.id}"
                             data-is-placeholder="${isPlaceholder ? '1' : '0'}">
                    <div class="d-flex justify-content-between align-items-center gap-1">
                        <span class="bp-tt-slot-time">${escapeHtml(sl.time_range)}</span>
                        <span class="d-inline-flex align-items-center gap-1">
                            ${isOffHours ? '<i class="bi bi-exclamation-triangle-fill text-warning" style="font-size:0.72rem;" title="Außerhalb der Stage-Spielzeit"></i>' : ''}
                            ${!sl.is_public ? '<i class="bi bi-lock-fill text-warning" style="font-size:0.68rem;" title="Nur intern"></i>' : ''}
                        </span>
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

            const stCfg = st.schedule_hours && st.schedule_hours[String(day.id)];
            const stRangeLabel = (stCfg && stCfg.active !== false && stCfg.start_time && stCfg.end_time)
                ? `${stCfg.start_time}–${stCfg.end_time}`
                : `${String(startHour).padStart(2, '0')}:00–${endHour >= 24 ? '23:59' : String(endHour).padStart(2, '0') + ':00'}`;
            const stStartMin = (stCfg && stCfg.active !== false)
                ? parseStageTimeToMin(stCfg.start_time, stCfg.start_hour ?? startHour)
                : startMin;
            const stEndMin = (stCfg && stCfg.active !== false)
                ? parseStageTimeToMin(stCfg.end_time, stCfg.end_hour ?? endHour)
                : endHour * 60;
            const gridEndMin = endHour * 60;
            let offHoursHtml = '';
            if (stStartMin > startMin) {
                const clampedEnd = Math.min(stStartMin, gridEndMin);
                const hPx = ((clampedEnd - startMin) / 60) * pxPerHour;
                if (hPx > 2) {
                    offHoursHtml += `<div class="bp-tt-offhours-zone border-bottom" style="top:0px; height:${hPx}px;"></div>`;
                }
            }
            if (stEndMin < gridEndMin) {
                const clampedStart = Math.max(stEndMin, startMin);
                const topPx = ((clampedStart - startMin) / 60) * pxPerHour;
                const hPx = ((gridEndMin - clampedStart) / 60) * pxPerHour;
                if (hPx > 2) {
                    offHoursHtml += `<div class="bp-tt-offhours-zone border-top" style="top:${topPx}px; height:${hPx}px;"></div>`;
                }
            }

            if (isInternalMode) {
                const publicSlots = stageSlots.filter(sl => Boolean(sl.is_public) && sl.slot_type !== 'changeover' && sl.slot_type !== 'soundcheck');
                const internalSlots = stageSlots.filter(sl => !sl.is_public || sl.slot_type === 'changeover' || sl.slot_type === 'soundcheck');
                colsHtml += `<div class="bp-tt-stage-col is-internal-2col flex-grow-1 border-end" data-stage-id="${st.id}">
                    <div class="bp-tt-col-header border-bottom px-3 py-2 d-flex align-items-center justify-content-between">
                        <div class="d-flex align-items-center gap-2 min-width-0">
                            ${(st.color && st.color.startsWith('#')) ? `<span class="bp-stage-dot" style="background-color:${escapeHtml(st.color)};"></span>` : `<span class="bp-stage-dot bg-${escapeHtml(st.color || 'primary')}"></span>`}
                            <span class="fw-bold text-truncate">${escapeHtml(st.name)}</span>
                            <span class="badge rounded-pill bg-body-secondary text-muted border fw-normal" style="font-size: 0.7rem;">${escapeHtml(stRangeLabel)}</span>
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
                                ${offHoursHtml}
                                ${renderSlotsHtml(publicSlots, stStartMin, stEndMin)}
                            </div>
                        </div>
                        <div class="bp-tt-subcol flex-grow-1 w-50">
                            <div class="bp-tt-subcol-head border-bottom px-2 d-flex align-items-center gap-1">
                                <i class="bi bi-lock text-warning"></i><span>Intern / Anweisungen</span>
                            </div>
                            <div class="bp-tt-col-body position-relative" style="height:${gridHeight}px;" data-stage-id="${st.id}" data-subcol-public="0">
                                ${linesHtml}
                                ${offHoursHtml}
                                ${renderSlotsHtml(internalSlots, stStartMin, stEndMin)}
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
                            <span class="badge rounded-pill bg-body-secondary text-muted border fw-normal" style="font-size: 0.7rem;">${escapeHtml(stRangeLabel)}</span>
                            <span class="badge rounded-pill bg-body-secondary text-muted border">${stageSlots.length}</span>
                        </div>
                        <button type="button" class="btn btn-xs mod-pill-btn mod-pill-btn--outline bp-tt-col-add-btn" data-stage-id="${st.id}" data-is-public="1" title="Slot auf dieser Stage anlegen">
                            <i class="bi bi-plus-lg"></i>
                        </button>
                    </div>
                    <div class="bp-tt-col-body position-relative" style="height:${gridHeight}px;" data-stage-id="${st.id}" data-subcol-public="1">
                        ${linesHtml}
                        ${offHoursHtml}
                        ${renderSlotsHtml(stageSlots, stStartMin, stEndMin)}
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
            bodyEl.addEventListener('click', e => {
                if (e.target.closest('.bp-tt-slot')) return;
                const rect = bodyEl.getBoundingClientRect();
                const offsetY = Math.max(0, e.clientY - rect.top);
                const rawMin = startMin + (offsetY / pxPerHour) * 60;
                const snappedStart = Math.max(0, Math.min(23 * 60 + 45, Math.floor(rawMin / 15) * 15));
                const snappedEnd = Math.min(24 * 60, snappedStart + 60);
                openQuickSlotPopover({
                    clientX: e.clientX,
                    clientY: e.clientY,
                    dayId: day.id,
                    stageId,
                    isPublic: isPubSubcol,
                    startTime: minutesToHHMM(snappedStart),
                    endTime: snappedEnd >= 24 * 60 ? '23:59' : minutesToHHMM(snappedEnd),
                });
            });
        });
    }

    function minutesToHHMM(totalMin) {
        const m = Math.max(0, Math.min(23 * 60 + 59, Math.round(totalMin)));
        const hh = String(Math.floor(m / 60)).padStart(2, '0');
        const mm = String(m % 60).padStart(2, '0');
        return `${hh}:${mm}`;
    }

    const quickPop = document.getElementById('bpTtQuickPopover');
    let quickCtx = null;
    let quickType = 'artist';

    function closeQuickSlotPopover() {
        if (quickPop) quickPop.hidden = true;
        quickCtx = null;
    }

    function setQuickType(nextType) {
        quickType = nextType || 'artist';
        if (!quickPop) return;
        quickPop.querySelectorAll('[data-quick-type]').forEach(btn => {
            btn.classList.toggle('active', btn.dataset.quickType === quickType);
        });
        const entryWrap = document.getElementById('bpTtQuickEntryWrap');
        if (entryWrap) entryWrap.hidden = (quickType !== 'artist');
        const titleEl = document.getElementById('bpTtQuickTitle');
        if (titleEl) {
            titleEl.placeholder = quickType === 'artist'
                ? 'Platzhalter-Name (optional, z. B. Headliner)'
                : (quickType === 'custom' ? 'Freitext-Titel...' : 'Bezeichnung (optional)');
        }
    }

    function openQuickSlotPopover(ctx) {
        if (!quickPop) {
            openSlotModal({ stageId: ctx.stageId, isPublic: ctx.isPublic });
            return;
        }
        quickCtx = ctx;
        const st = state.stages.find(s => s.id === ctx.stageId);
        const day = state.days.find(d => d.id === ctx.dayId);
        const dotEl = document.getElementById('bpTtQuickStageDot');
        if (dotEl && st) {
            dotEl.className = 'bp-stage-dot flex-shrink-0';
            if (st.color && st.color.startsWith('#')) {
                dotEl.style.backgroundColor = st.color;
            } else {
                dotEl.style.backgroundColor = '';
                dotEl.classList.add(`bg-${st.color || 'primary'}`);
            }
        }
        const titleEl = document.getElementById('bpTtQuickHeaderTitle');
        if (titleEl) {
            titleEl.textContent = `${st ? st.name : 'Stage'}${day ? ' · ' + day.label : ''}`;
        }
        document.getElementById('bpTtQuickStart').value = ctx.startTime || '14:00';
        document.getElementById('bpTtQuickEnd').value = ctx.endTime || '15:00';
        document.getElementById('bpTtQuickEntry').value = '';
        document.getElementById('bpTtQuickTitle').value = '';
        setQuickType(ctx.isPublic === false ? 'changeover' : 'artist');

        quickPop.hidden = false;
        const popRect = quickPop.getBoundingClientRect();
        const pad = 12;
        const left = Math.max(pad, Math.min(window.innerWidth - popRect.width - pad, ctx.clientX + 10));
        const top = Math.max(pad, Math.min(window.innerHeight - popRect.height - pad, ctx.clientY - 24));
        quickPop.style.left = `${left}px`;
        quickPop.style.top = `${top}px`;

        const inp = document.getElementById('bpTtQuickTitle');
        if (inp) setTimeout(() => inp.focus(), 10);
    }

    if (quickPop) {
        quickPop.querySelectorAll('[data-quick-type]').forEach(btn => {
            btn.addEventListener('click', () => setQuickType(btn.dataset.quickType));
        });
        document.getElementById('bpTtQuickCloseBtn')?.addEventListener('click', closeQuickSlotPopover);
        document.getElementById('bpTtQuickCancelBtn')?.addEventListener('click', closeQuickSlotPopover);
        document.getElementById('bpTtQuickMoreBtn')?.addEventListener('click', () => {
            if (!quickCtx) return;
            const ctx = { ...quickCtx };
            const sTime = document.getElementById('bpTtQuickStart').value;
            const eTime = document.getElementById('bpTtQuickEnd').value;
            const eId = document.getElementById('bpTtQuickEntry').value;
            const tVal = document.getElementById('bpTtQuickTitle').value.trim();
            const qType = quickType;
            closeQuickSlotPopover();
            openSlotModal({ stageId: ctx.stageId, isPublic: ctx.isPublic, slotType: qType });
            setPillDateTimeValue('bpTtSlotStart', sTime);
            setPillDateTimeValue('bpTtSlotEnd', eTime);
            if (qType === 'artist' && eId) setPillSelectValue('bpTtSlotEntry', eId);
            if (tVal) document.getElementById('bpTtSlotTitle').value = tVal;
        });

        async function saveQuickSlot() {
            if (!quickCtx) return;
            const entryVal = quickType === 'artist' ? document.getElementById('bpTtQuickEntry').value : '';
            const titleVal = document.getElementById('bpTtQuickTitle').value.trim();
            const payload = {
                stage_id: quickCtx.stageId,
                day_id: quickCtx.dayId,
                start_time: document.getElementById('bpTtQuickStart').value || '14:00',
                end_time: document.getElementById('bpTtQuickEnd').value || '15:00',
                slot_type: quickType,
                entry_id: entryVal ? Number(entryVal) : null,
                title: titleVal,
                is_public: quickCtx.isPublic !== false && quickType !== 'changeover',
            };
            const resp = await fetch(`/booking-personal/api/event/${eventId}/timetable/slots`, {
                method: 'POST',
                headers: getHeaders(),
                body: JSON.stringify(payload),
            });
            const data = await resp.json();
            if (data.success && data.slot) {
                state.slots.push(data.slot);
                closeQuickSlotPopover();
                renderGrid();
                renderList();
                setStatus(appEl.dataset.i18nSaved || 'Gespeichert');
            }
        }

        document.getElementById('bpTtQuickSaveBtn')?.addEventListener('click', saveQuickSlot);
        quickPop.addEventListener('keydown', e => {
            if (e.key === 'Enter' && e.target.tagName !== 'BUTTON') {
                e.preventDefault();
                saveQuickSlot();
            } else if (e.key === 'Escape') {
                closeQuickSlotPopover();
            }
        });
        document.addEventListener('mousedown', e => {
            if (quickPop.hidden) return;
            if (quickPop.contains(e.target)) return;
            if (e.target.closest('.bp-tt-col-body')) return;
            closeQuickSlotPopover();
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

    function renderOverviewFieldValue(field, rawVal, fileNames, fileMeta) {
        if (rawVal === null || rawVal === undefined || rawVal === '' || rawVal === '-') {
            return '<span class="text-muted">—</span>';
        }
        if (field.field_type === 'file_upload' || field.field_type === 'image_upload') {
            const items = Array.isArray(rawVal) ? rawVal : [rawVal];
            const valid = items.filter(Boolean);
            if (!valid.length) return '<span class="text-muted">—</span>';
            return `<div class="d-flex flex-wrap gap-1.5 bp-tt-overview-file-list">${valid.map(url => {
                const name = (fileNames && fileNames[url]) || String(url).split('/').pop() || 'Datei';
                const ext = name.includes('.') ? name.split('.').pop().toLowerCase() : '';
                const meta = fileMeta && fileMeta[url];
                const ooUrl = meta && meta.eurooffice_url;
                if (ooUrl) {
                    return `<a href="${escapeHtml(ooUrl)}" class="badge rounded-pill bg-body-secondary text-body border text-decoration-none px-2.5 py-1 bp-tt-overview-oo-link" title="In Euro-Office bearbeiten">
                        <i class="bi bi-pencil-square me-1 text-primary"></i>${escapeHtml(name)}
                    </a>`;
                }
                const icon = field.field_type === 'image_upload' ? 'bi-image' : (ext === 'pdf' ? 'bi-file-earmark-pdf' : 'bi-paperclip');
                return `<a href="${escapeHtml(url)}"
                           class="badge rounded-pill bg-body-secondary text-body border text-decoration-none px-2.5 py-1 bp-tt-overview-preview-link"
                           data-bp-preview-src="${escapeHtml(url)}"
                           data-bp-preview-name="${escapeHtml(name)}"
                           data-bp-preview-ext="${escapeHtml(ext)}"
                           data-bp-preview-kind="${field.field_type === 'image_upload' ? 'image' : ''}">
                    <i class="bi ${icon} me-1"></i>${escapeHtml(name)}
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
            const fileMeta = data.file_meta || {};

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
                        <div class="col-sm-8">${renderOverviewFieldValue(f, customData[f.field_key], fileNames, fileMeta)}</div>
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

            bodyEl.querySelectorAll('.bp-tt-overview-preview-link').forEach(link => {
                link.addEventListener('click', function (ev) {
                    if (typeof window.openBpMediaPreview !== 'function') return;
                    ev.preventDefault();
                    const wrap = link.closest('.bp-tt-overview-file-list');
                    const allLinks = wrap
                        ? Array.from(wrap.querySelectorAll('.bp-tt-overview-preview-link[data-bp-preview-src]'))
                        : [link];
                    const previewItems = allLinks.map(el => ({
                        src: el.dataset.bpPreviewSrc,
                        title: el.dataset.bpPreviewName || 'Datei',
                        ext: el.dataset.bpPreviewExt || '',
                        kind: el.dataset.bpPreviewKind || ''
                    }));
                    const idx = Math.max(0, allLinks.indexOf(link));
                    window.openBpMediaPreview(previewItems, idx);
                });
            });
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
        const slotColor = (sl && sl.color) ? sl.color : '';
        const colorValEl = document.getElementById('bpTtSlotColorValue');
        const colorPickerEl = document.getElementById('bpTtSlotColor');
        if (colorValEl) colorValEl.value = slotColor;
        if (colorPickerEl && slotColor.startsWith('#')) colorPickerEl.value = slotColor;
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
            color: (document.getElementById('bpTtSlotColorValue')?.value || '').trim(),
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
            ptAlert(data.error || 'Fehler beim Speichern.', 'danger');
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
    // DAY MODAL (CREATE, EDIT, DELETE)
    // -----------------------------------------------------------------
    const dayModalEl = document.getElementById('bpTtDayModal');
    const dayModal = dayModalEl ? new bootstrap.Modal(dayModalEl) : null;

    function syncDayTabsAndSelect() {
        const tabsWrap = document.getElementById('bpTtDaysTabs');
        if (tabsWrap) {
            tabsWrap.innerHTML = '';
            state.days.forEach(d => {
                const wrap = document.createElement('div');
                const isActive = d.id === activeDayId;
                wrap.className = `bp-tt-day-seg-item d-inline-flex align-items-center ${isActive ? 'is-active' : ''}`;
                wrap.dataset.dayId = d.id;

                const dayBtn = document.createElement('button');
                dayBtn.type = 'button';
                dayBtn.className = `bp-tt-day-btn ${isActive ? 'active' : ''}`;
                dayBtn.dataset.dayId = d.id;
                dayBtn.dataset.startHour = d.start_hour;
                dayBtn.dataset.endHour = d.end_hour;
                const lblSpan = document.createElement('span');
                lblSpan.textContent = d.label;
                dayBtn.appendChild(lblSpan);

                const editBtn = document.createElement('button');
                editBtn.type = 'button';
                editBtn.className = `bp-tt-day-edit-btn ${isActive ? '' : 'd-none'}`;
                editBtn.dataset.dayId = d.id;
                editBtn.title = appEl.dataset.i18nEditDay || 'Tag bearbeiten';
                editBtn.setAttribute('aria-label', appEl.dataset.i18nEditDay || 'Tag bearbeiten');
                editBtn.innerHTML = '<i class="bi bi-pencil" aria-hidden="true"></i>';

                wrap.appendChild(dayBtn);
                wrap.appendChild(editBtn);
                tabsWrap.appendChild(wrap);
            });
            bindDayTabEvents();
        }

        const daySelect = document.getElementById('bpTtSlotDay');
        if (daySelect) {
            const prevVal = daySelect.value;
            daySelect.innerHTML = '';
            state.days.forEach(d => {
                const opt = document.createElement('option');
                opt.value = d.id;
                opt.textContent = d.label;
                daySelect.appendChild(opt);
            });
            if (state.days.some(d => String(d.id) === String(prevVal))) {
                daySelect.value = prevVal;
            } else if (state.days.length) {
                daySelect.value = state.days[0].id;
            }
            if (window.InventoryPillSelect) {
                window.InventoryPillSelect.enhanceAll(daySelect.parentElement || document);
            }
        }
    }

    function openDayModal(dayObj = null) {
        if (!dayModal) return;
        const idEl = document.getElementById('bpTtDayId');
        const titleEl = document.getElementById('bpTtDayModalTitle');
        const labelEl = document.getElementById('bpTtDayLabelInput');
        const dateEl = document.getElementById('bpTtDayDateInput');
        const startEl = document.getElementById('bpTtDayStartHour');
        const endEl = document.getElementById('bpTtDayEndHour');
        const saveBtn = document.getElementById('bpTtDaySaveBtn');
        const delBtn = document.getElementById('bpTtDayDeleteBtn');

        if (dayObj) {
            if (idEl) idEl.value = dayObj.id;
            if (titleEl) titleEl.textContent = appEl.dataset.i18nEditDay || 'Tag bearbeiten';
            if (labelEl) labelEl.value = dayObj.label || '';
            if (dateEl) dateEl.value = dayObj.day_date || '';
            if (startEl) startEl.value = dayObj.start_hour ?? 0;
            if (endEl) endEl.value = dayObj.end_hour ?? 24;
            if (saveBtn) saveBtn.textContent = appEl.dataset.i18nSave || 'Speichern';
            if (delBtn) {
                delBtn.classList.remove('d-none');
                delBtn.disabled = state.days.length <= 1;
                delBtn.title = state.days.length <= 1 ? (appEl.dataset.i18nDayMinOne || 'Mindestens ein Tag muss bestehen bleiben.') : '';
            }
        } else {
            if (idEl) idEl.value = '';
            if (titleEl) titleEl.textContent = appEl.dataset.i18nAddDay || 'Tag hinzufügen';
            if (labelEl) labelEl.value = '';
            if (dateEl) dateEl.value = '';
            if (startEl) startEl.value = 0;
            if (endEl) endEl.value = 24;
            if (saveBtn) saveBtn.textContent = appEl.dataset.i18nAdd || 'Hinzufügen';
            if (delBtn) delBtn.classList.add('d-none');
        }
        dayModal.show();
    }

    function bindDayTabEvents() {
        document.querySelectorAll('.bp-tt-day-btn').forEach(btn => {
            btn.addEventListener('click', () => {
                activeDayId = Number(btn.dataset.dayId);
                document.querySelectorAll('.bp-tt-day-seg-item').forEach(seg => {
                    const act = Number(seg.dataset.dayId) === activeDayId;
                    seg.classList.toggle('is-active', act);
                    seg.querySelector('.bp-tt-day-btn')?.classList.toggle('active', act);
                    seg.querySelector('.bp-tt-day-edit-btn')?.classList.toggle('d-none', !act);
                });
                renderAll();
            });
            btn.addEventListener('dblclick', () => {
                const dayObj = state.days.find(d => d.id === Number(btn.dataset.dayId));
                if (dayObj) openDayModal(dayObj);
            });
        });

        document.querySelectorAll('.bp-tt-day-edit-btn').forEach(btn => {
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                const dayObj = state.days.find(d => d.id === Number(btn.dataset.dayId));
                if (dayObj) openDayModal(dayObj);
            });
        });
    }

    document.getElementById('bpTtAddDayBtn')?.addEventListener('click', () => openDayModal(null));

    document.getElementById('bpTtDaySaveBtn')?.addEventListener('click', async () => {
        const dayId = document.getElementById('bpTtDayId')?.value;
        const label = document.getElementById('bpTtDayLabelInput')?.value.trim();
        const dayDate = document.getElementById('bpTtDayDateInput')?.value || null;
        const startHour = Number(document.getElementById('bpTtDayStartHour')?.value ?? 0);
        const endHour = Number(document.getElementById('bpTtDayEndHour')?.value ?? 24);
        if (!label) return;

        const url = dayId
            ? `/booking-personal/api/event/${eventId}/timetable/day/${dayId}/update`
            : `/booking-personal/api/event/${eventId}/timetable/days`;

        const resp = await fetch(url, {
            method: 'POST',
            headers: getHeaders(),
            body: JSON.stringify({ label, day_date: dayDate, start_hour: startHour, end_hour: endHour }),
        });
        const data = await resp.json();
        if (data.success) {
            if (dayId) {
                const idx = state.days.findIndex(d => d.id === Number(dayId));
                if (idx >= 0) state.days[idx] = data.day;
            } else {
                state.days.push(data.day);
                activeDayId = data.day.id;
            }
            syncDayTabsAndSelect();
            dayModal?.hide();
            renderAll();
            setStatus(appEl.dataset.i18nSaved || 'Gespeichert');
        } else if (data.error) {
            ptAlert(data.error, 'danger');
        }
    });

    document.getElementById('bpTtDayDeleteBtn')?.addEventListener('click', async () => {
        const dayId = Number(document.getElementById('bpTtDayId')?.value);
        if (!dayId || state.days.length <= 1) return;
        const confirmMsg = appEl.dataset.i18nDeleteDayConfirm || 'Diesen Tag und alle zugehörigen Slots wirklich löschen?';
        if (!window.confirm(confirmMsg)) return;

        const resp = await fetch(`/booking-personal/api/event/${eventId}/timetable/day/${dayId}/delete`, {
            method: 'POST',
            headers: getHeaders(),
        });
        const data = await resp.json();
        if (data.success) {
            state.days = state.days.filter(d => d.id !== dayId);
            state.slots = state.slots.filter(s => s.day_id !== dayId);
            if (activeDayId === dayId) {
                activeDayId = state.days[0]?.id || null;
            }
            syncDayTabsAndSelect();
            dayModal?.hide();
            renderAll();
            setStatus(appEl.dataset.i18nSaved || 'Gespeichert');
        } else if (data.error) {
            ptAlert(data.error, 'danger');
        }
    });

    // -----------------------------------------------------------------
    // TOOLBAR CONTROLS
    // -----------------------------------------------------------------
    document.getElementById('bpTtAddSlotBtn')?.addEventListener('click', () => openSlotModal());
    document.getElementById('bpTtMobileAddSlotBtn')?.addEventListener('click', () => openSlotModal());
    document.getElementById('bpTtPoolNewPlaceholderBtn')?.addEventListener('click', () => openSlotModal({ slotType: 'custom' }));

    function setPoolCollapsed(collapsed) {
        const pool = document.getElementById('bpTtPoolPanel');
        const expandBtn = document.getElementById('bpTtPoolExpandBtn');
        if (!pool) return;
        pool.classList.toggle('d-none', collapsed);
        if (expandBtn) expandBtn.classList.toggle('d-none', !collapsed);
    }
    document.getElementById('bpTtPoolCollapseBtn')?.addEventListener('click', () => setPoolCollapsed(true));
    document.getElementById('bpTtPoolExpandBtn')?.addEventListener('click', () => setPoolCollapsed(false));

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

    bindDayTabEvents();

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

    const slotColorInput = document.getElementById('bpTtSlotColor');
    const slotColorVal = document.getElementById('bpTtSlotColorValue');
    slotColorInput?.addEventListener('input', () => {
        if (slotColorVal) slotColorVal.value = slotColorInput.value;
    });
    document.querySelectorAll('#bpTtSlotColorPresets .bp-tt-color-swatch').forEach(btn => {
        btn.addEventListener('click', () => {
            const c = btn.dataset.color || '';
            if (slotColorVal) slotColorVal.value = c;
            if (slotColorInput && c) slotColorInput.value = c;
        });
    });
    document.getElementById('bpTtSlotColorResetBtn')?.addEventListener('click', () => {
        if (slotColorVal) slotColorVal.value = '';
    });

    if (window.InventoryPillSelect) {
        window.InventoryPillSelect.enhanceAll(document);
    }
    if (window.enhancePillDateTimeInputs) {
        window.enhancePillDateTimeInputs(document);
    }

    renderCustomFieldsModalList();
    renderAll();
});
