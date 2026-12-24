/**
 * Chunked upload + background job polling for large .prismateams backup imports.
 * Shared by Settings -> Admin Backup and Setup -> Import Backup.
 */
(function () {
    'use strict';

    function getCsrfToken(form) {
        var meta = document.querySelector('meta[name="csrf-token"]');
        if (meta && meta.getAttribute('content')) {
            return meta.getAttribute('content');
        }
        var input = form ? form.querySelector('input[name="csrf_token"]') : null;
        return input ? input.value : '';
    }

    function formatTemplate(tpl, vars) {
        var out = tpl || '';
        Object.keys(vars || {}).forEach(function (key) {
            out = out.replace(new RegExp('\\{' + key + '\\}', 'g'), String(vars[key]));
        });
        return out;
    }

    async function fetchJson(url, options) {
        var resp = await fetch(url, options);
        var data = null;
        try {
            data = await resp.json();
        } catch (_err) {
            data = null;
        }
        if (!resp.ok || !data || data.success === false) {
            var msg = (data && (data.error || data.message)) || ('HTTP ' + resp.status);
            throw new Error(msg);
        }
        return data;
    }

    async function uploadChunkWithRetry(chunkUrl, csrfToken, uploadId, chunkIndex, blob, maxRetries) {
        var attempt = 0;
        while (true) {
            try {
                var fd = new FormData();
                fd.append('upload_id', uploadId);
                fd.append('chunk_index', String(chunkIndex));
                fd.append('chunk', blob, 'chunk.part');
                return await fetchJson(chunkUrl, {
                    method: 'POST',
                    headers: csrfToken ? { 'X-CSRFToken': csrfToken } : {},
                    body: fd,
                });
            } catch (err) {
                attempt += 1;
                if (attempt > maxRetries) {
                    throw err;
                }
                await new Promise(function (resolve) { setTimeout(resolve, 600 * attempt); });
            }
        }
    }

    window.initChunkedBackupImport = function initChunkedBackupImport(opts) {
        var form = document.getElementById(opts.formId);
        var overlay = document.getElementById('backupImportOverlay');
        if (!form || !overlay || typeof fetch === 'undefined') {
            return;
        }

        var fileInput = document.getElementById(opts.fileInputId || 'backup_file');
        var statusText = document.getElementById('backupImportStatusText');
        var progressWrap = document.getElementById('backupImportProgressWrap');
        var progressBar = document.getElementById('backupImportProgressBar');
        var spinner = document.getElementById('backupImportSpinner');
        var errorBox = document.getElementById('backupImportErrorBox');
        var closeBtn = document.getElementById('backupImportCloseBtn');

        var msgUploading = overlay.getAttribute('data-msg-uploading') || 'Uploading ({percent}%)…';
        var msgImporting = overlay.getAttribute('data-msg-importing') || 'Restoring ({percent}%)…';
        var msgErrorTpl = overlay.getAttribute('data-msg-error') || 'Upload error: {error}';
        var msgNoFile = overlay.getAttribute('data-msg-no-file') || 'Please select a file.';
        var msgNoCats = overlay.getAttribute('data-msg-no-categories') || 'Please select at least one category.';
        var defaultHint = statusText ? statusText.textContent : '';

        function setProgress(percent, text) {
            var p = Math.max(0, Math.min(100, Math.round(percent)));
            if (progressWrap) progressWrap.hidden = false;
            if (progressBar) {
                progressBar.style.width = p + '%';
                progressBar.setAttribute('aria-valuenow', String(p));
            }
            if (statusText && text) {
                statusText.textContent = text;
            }
        }

        function resetOverlay() {
            overlay.hidden = true;
            if (spinner) spinner.hidden = false;
            if (progressWrap) progressWrap.hidden = true;
            if (progressBar) {
                progressBar.style.width = '0%';
                progressBar.setAttribute('aria-valuenow', '0');
            }
            if (errorBox) {
                errorBox.hidden = true;
                errorBox.textContent = '';
            }
            if (closeBtn) closeBtn.hidden = true;
            if (statusText) statusText.textContent = defaultHint;
        }

        function showError(message) {
            if (spinner) spinner.hidden = true;
            if (errorBox) {
                errorBox.textContent = message;
                errorBox.hidden = false;
            }
            if (closeBtn) closeBtn.hidden = false;
        }

        if (closeBtn) {
            closeBtn.addEventListener('click', resetOverlay);
        }

        window.addEventListener('pageshow', function (evt) {
            if (evt.persisted) {
                resetOverlay();
            }
        });

        form.addEventListener('submit', async function (evt) {
            if (evt.submitter && evt.submitter.value && evt.submitter.value !== 'import') {
                return;
            }
            evt.preventDefault();

            var file = fileInput && fileInput.files ? fileInput.files[0] : null;
            if (!file) {
                overlay.hidden = false;
                showError(msgNoFile);
                return;
            }

            var categories = [];
            form.querySelectorAll('input[name="import_categories"]:checked').forEach(function (cb) {
                categories.push(cb.value);
            });
            if (categories.length === 0) {
                if (opts.allowEmptyCategories) {
                    categories = ['all'];
                } else {
                    overlay.hidden = false;
                    showError(msgNoCats);
                    return;
                }
            }

            var reset2faInput = form.querySelector('input[name="reset_2fa"]');
            var reset2fa = reset2faInput ? !!reset2faInput.checked : false;
            var csrfToken = getCsrfToken(form);

            resetOverlay();
            overlay.hidden = false;

            try {
                var defaultChunkSize = 4 * 1024 * 1024;
                var totalChunks = Math.max(1, Math.ceil(file.size / defaultChunkSize));
                setProgress(0, formatTemplate(msgUploading, { percent: 0 }));

                var initData = await fetchJson(opts.initUrl, {
                    method: 'POST',
                    headers: Object.assign(
                        { 'Content-Type': 'application/json' },
                        csrfToken ? { 'X-CSRFToken': csrfToken } : {}
                    ),
                    body: JSON.stringify({
                        filename: file.name,
                        total_size: file.size,
                        total_chunks: totalChunks,
                    }),
                });

                var uploadId = initData.upload_id;
                var chunkSize = initData.chunk_size || defaultChunkSize;
                totalChunks = Math.max(1, Math.ceil(file.size / chunkSize));

                for (var idx = 0; idx < totalChunks; idx += 1) {
                    var start = idx * chunkSize;
                    var end = Math.min(file.size, start + chunkSize);
                    var blob = file.slice(start, end);
                    await uploadChunkWithRetry(opts.chunkUrl, csrfToken, uploadId, idx, blob, 3);
                    var uploadPct = Math.round(((idx + 1) / totalChunks) * 100);
                    setProgress(uploadPct, formatTemplate(msgUploading, { percent: uploadPct }));
                }

                setProgress(1, formatTemplate(msgImporting, { percent: 1 }));
                var completeData = await fetchJson(opts.completeUrl, {
                    method: 'POST',
                    headers: Object.assign(
                        { 'Content-Type': 'application/json' },
                        csrfToken ? { 'X-CSRFToken': csrfToken } : {}
                    ),
                    body: JSON.stringify({
                        upload_id: uploadId,
                        import_categories: categories,
                        reset_2fa: reset2fa,
                    }),
                });

                var jobId = completeData.job_id;
                var statusUrl = opts.statusUrlTemplate.replace('__JOB_ID__', encodeURIComponent(jobId));

                while (true) {
                    await new Promise(function (resolve) { setTimeout(resolve, 900); });
                    var job = await fetchJson(statusUrl, { method: 'GET' });
                    if (job.status === 'completed') {
                        setProgress(100, formatTemplate(msgImporting, { percent: 100 }));
                        await fetchJson(statusUrl + '?flash=1', { method: 'GET' });
                        window.location.href = opts.successRedirectUrl;
                        return;
                    }
                    if (job.status === 'failed') {
                        throw new Error(job.error || 'Import failed');
                    }
                    var pct = typeof job.percent === 'number' ? job.percent : 5;
                    setProgress(pct, formatTemplate(msgImporting, { percent: pct }));
                }
            } catch (err) {
                showError(formatTemplate(msgErrorTpl, { error: err && err.message ? err.message : String(err) }));
            }
        });
    };
})();
