/**
 * Inline editing and keyboard/tablet/iOS grid navigation for duty roster table cells and day notes.
 */
(function () {
    'use strict';

    var cfg = window.DUTY_ROSTER;
    if (!cfg || !cfg.cellUrl) return;

    var i18n = cfg.i18n || {};

    function csrfHeaders() {
        return {
            'X-Requested-With': 'XMLHttpRequest',
            'X-CSRFToken': cfg.csrfToken || '',
        };
    }

    function notify(message, category) {
        var msg = String(message || '');
        if (!msg) return;
        if (typeof window.showAppBanner === 'function') {
            window.showAppBanner(msg, category || 'danger');
            return;
        }
        console.warn(msg);
    }

    function parseJsonResponse(r) {
        return r.text().then(function (text) {
            var data = null;
            if (text) {
                try {
                    data = JSON.parse(text);
                } catch (err) {
                    data = null;
                }
            }
            return { okHttp: r.ok, status: r.status, data: data };
        });
    }

    function postForm(url, data) {
        var body = new URLSearchParams();
        Object.keys(data).forEach(function (k) {
            body.append(k, data[k] == null ? '' : String(data[k]));
        });
        if (cfg.csrfToken) body.append('csrf_token', cfg.csrfToken);
        return fetch(url, {
            method: 'POST',
            headers: Object.assign({
                'Content-Type': 'application/x-www-form-urlencoded',
                'Accept': 'application/json',
            }, csrfHeaders()),
            body: body.toString(),
            credentials: 'same-origin',
        }).then(parseJsonResponse);
    }

    function errorMessage(result, fallback) {
        if (result && result.data && result.data.message) {
            return String(result.data.message);
        }
        if (result && result.data && result.data.error) {
            var code = String(result.data.error);
            if (code === 'denied' && i18n.cellDenied) return i18n.cellDenied;
            if (code === 'not_found' && i18n.cellNotFound) return i18n.cellNotFound;
            if (code === 'inactive' && i18n.cellInactive) return i18n.cellInactive;
        }
        if (result && result.status === 403 && i18n.cellDenied) return i18n.cellDenied;
        if (result && result.status === 404 && i18n.cellNotFound) return i18n.cellNotFound;
        return fallback || i18n.cellSaveFailed || 'Speichern fehlgeschlagen.';
    }

    function updateKwHours(columnId, week, hours) {
        document.querySelectorAll(
            'td.duty-kw-hours-cell[data-kw-hours-col="' + columnId + '"][data-week="' + week + '"] .duty-kw-hours-val,' +
            '[data-kw-hours-col="' + columnId + '"][data-week="' + week + '"] .duty-kw-hours-val'
        ).forEach(function (el) {
            el.textContent = hours;
        });
    }

    function updateVacationPill(columnId, remaining) {
        if (remaining == null || columnId == null) return;
        document.querySelectorAll(
            '.duty-vacation-pill[data-vacation-col="' + columnId + '"]'
        ).forEach(function (el) {
            el.textContent = remaining + 'U';
        });
    }

    function updateOvertimePill(columnId, overtimeYtd) {
        if (overtimeYtd == null || columnId == null) return;
        document.querySelectorAll(
            '.duty-overtime-pill[data-overtime-col="' + columnId + '"]'
        ).forEach(function (el) {
            var num = Number(overtimeYtd);
            if (isNaN(num)) return;
            el.classList.remove('duty-mini-pill--ok', 'duty-mini-pill--warn');
            if (num === 0) {
                el.textContent = '+-0h';
            } else if (num > 0) {
                el.textContent = '+' + num.toFixed(1) + 'h';
                el.classList.add('duty-mini-pill--ok');
            } else {
                el.textContent = num.toFixed(1) + 'h';
                el.classList.add('duty-mini-pill--warn');
            }
        });
    }

    function formatCellDiff(diff) {
        if (!diff) return '';
        if (diff.total_minutes === 0) {
            return '0';
        }
        var prefix = diff.sign === '+' ? '+' : '-';
        var mins = String(diff.minutes || 0);
        if (mins.length < 2) mins = '0' + mins;
        return prefix + (diff.hours || 0) + ':' + mins;
    }

    function updateCellDiff(cell, diff, details) {
        if (!cell) return;
        var pill = cell.querySelector('.duty-diff-pill--table');
        if (!pill) return;
        pill.classList.remove('duty-diff-pill--pos', 'duty-diff-pill--neg', 'duty-diff-pill--zero', 'd-none');
        if (!diff) {
            pill.textContent = '';
            pill.removeAttribute('data-diff-details');
            pill.classList.add('d-none');
            return;
        }
        pill.textContent = formatCellDiff(diff);
        if (details) {
            pill.setAttribute('data-diff-details', JSON.stringify(details));
        } else {
            pill.removeAttribute('data-diff-details');
        }
        if (diff.sign === '+') {
            pill.classList.add('duty-diff-pill--pos');
        } else if (diff.sign === '-') {
            pill.classList.add('duty-diff-pill--neg');
        } else {
            pill.classList.add('duty-diff-pill--zero');
        }
    }

    /* ——— Grid Navigation (PC, Tablet & iOS external/virtual keyboards) ——— */
    function buildGrid() {
        var rows = [];
        document.querySelectorAll('.duty-roster-table tbody tr.duty-day-row').forEach(function (tr) {
            var rowSlots = [];
            var whatsInput = tr.querySelector('.duty-whats-input');
            rowSlots.push(whatsInput || null);
            tr.querySelectorAll('td.duty-cell').forEach(function (td) {
                rowSlots.push(td.querySelector('.duty-cell-input') || null);
            });
            rows.push(rowSlots);
        });
        return rows;
    }

    function locateInput(grid, target) {
        for (var r = 0; r < grid.length; r++) {
            for (var c = 0; c < grid[r].length; c++) {
                if (grid[r][c] === target) {
                    return { r: r, c: c };
                }
            }
        }
        return null;
    }

    function focusInput(input) {
        if (!input) return;
        input.focus({ preventScroll: false });
        if (typeof input.scrollIntoView === 'function') {
            try {
                input.scrollIntoView({ block: 'nearest', inline: 'nearest' });
            } catch (err) {
                input.scrollIntoView();
            }
        }
        if (typeof input.select === 'function' && input.value) {
            try {
                input.setSelectionRange(input.value.length, input.value.length);
            } catch (err) {
                /* iOS/non-text input fallback */
            }
        }
    }

    function moveInGrid(current, dr, dc) {
        var grid = buildGrid();
        var pos = locateInput(grid, current);
        if (!pos) return false;
        var r = pos.r + dr;
        var c = pos.c + dc;
        while (r >= 0 && r < grid.length && c >= 0 && c < (grid[r] ? grid[r].length : 0)) {
            if (grid[r][c]) {
                focusInput(grid[r][c]);
                return true;
            }
            r += dr;
            c += dc;
        }
        return false;
    }

    function shouldMoveHorizontal(input, dir) {
        var val = input.value || '';
        if (!val) return true;
        var start = input.selectionStart;
        var end = input.selectionEnd;
        if (start == null || end == null) return true;
        if (dir < 0) return start === 0 && end === 0;
        return start === val.length && end === val.length;
    }

    function attachNav(input, saveFn) {
        input.addEventListener('keydown', function (e) {
            var key = e.key || '';
            var code = e.keyCode || 0;
            if (key === 'Enter' || code === 13) {
                e.preventDefault();
                if (saveFn) saveFn();
                var moved = moveInGrid(input, e.shiftKey ? -1 : 1, 0);
                if (!moved) {
                    input.blur();
                }
                return;
            }
            if (key === 'ArrowDown' || key === 'Down' || code === 40) {
                e.preventDefault();
                if (saveFn) saveFn();
                moveInGrid(input, 1, 0);
                return;
            }
            if (key === 'ArrowUp' || key === 'Up' || code === 38) {
                e.preventDefault();
                if (saveFn) saveFn();
                moveInGrid(input, -1, 0);
                return;
            }
            if (key === 'ArrowRight' || key === 'Right' || code === 39) {
                if (shouldMoveHorizontal(input, 1)) {
                    e.preventDefault();
                    if (saveFn) saveFn();
                    moveInGrid(input, 0, 1);
                }
                return;
            }
            if (key === 'ArrowLeft' || key === 'Left' || code === 37) {
                if (shouldMoveHorizontal(input, -1)) {
                    e.preventDefault();
                    if (saveFn) saveFn();
                    moveInGrid(input, 0, -1);
                }
            }
        });
    }

    document.querySelectorAll('.duty-cell-input').forEach(function (input) {
        var cell = input.closest('.duty-cell');
        if (!cell) return;
        var last = input.value;
        var saving = false;

        function save() {
            if (saving || input.value === last) return;
            var dayId = cell.getAttribute('data-day-id');
            var columnId = cell.getAttribute('data-column-id');
            var attempted = input.value;
            saving = true;
            input.classList.add('is-saving');
            postForm(cfg.cellUrl, {
                day_id: dayId,
                column_id: columnId,
                value: attempted,
            }).then(function (result) {
                var res = result && result.data;
                if (!result.okHttp || !res || !res.ok) {
                    input.value = last;
                    notify(errorMessage(result, i18n.cellSaveFailed), 'danger');
                    return;
                }
                last = res.display || '';
                input.value = last;
                if (typeof res.week_hours === 'number' && res.week != null) {
                    updateKwHours(columnId, res.week, res.week_hours);
                }
                if (Object.prototype.hasOwnProperty.call(res, 'vacation_remaining')) {
                    updateVacationPill(columnId, res.vacation_remaining);
                }
                if (Object.prototype.hasOwnProperty.call(res, 'overtime_ytd')) {
                    updateOvertimePill(columnId, res.overtime_ytd);
                }
                if (Object.prototype.hasOwnProperty.call(res, 'cell_diff')) {
                    updateCellDiff(cell, res.cell_diff, res.cell_diff_details);
                }
            }).catch(function () {
                input.value = last;
                notify(i18n.cellSaveFailed || 'Speichern fehlgeschlagen.', 'danger');
            }).then(function () {
                saving = false;
                input.classList.remove('is-saving');
            });
        }

        input.addEventListener('blur', save);
        attachNav(input, save);
    });

    document.querySelectorAll('.duty-whats-input').forEach(function (input) {
        var last = input.value;
        var dayId = input.getAttribute('data-day-id');
        var saving = false;

        function save() {
            if (saving || input.value === last || !dayId) return;
            var url = (cfg.dayUrlBase || '').replace(/\/0(\/?)$/, '/' + dayId + '$1');
            if (!url || url.indexOf(String(dayId)) === -1) {
                url = '/duty-roster/team/' + cfg.rosterId + '/day/' + dayId;
            }
            var attempted = input.value;
            saving = true;
            input.classList.add('is-saving');
            postForm(url, { whats_happening: attempted }).then(function (result) {
                var res = result && result.data;
                if (!result.okHttp || !res || !res.ok) {
                    input.value = last;
                    notify(errorMessage(result, i18n.daySaveFailed), 'danger');
                    return;
                }
                last = attempted;
            }).catch(function () {
                input.value = last;
                notify(i18n.daySaveFailed || 'Speichern fehlgeschlagen.', 'danger');
            }).then(function () {
                saving = false;
                input.classList.remove('is-saving');
            });
        }

        input.addEventListener('blur', save);
        attachNav(input, save);
    });
})();
