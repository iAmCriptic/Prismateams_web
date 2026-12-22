/**
 * Apple (iOS / iPadOS / macOS Safari & PWA) PDF Download & Navigation Helper.
 *
 * On iPadOS / iOS (especially in standalone PWA mode) and macOS Safari,
 * navigating directly to a PDF URL (via <a href>, <form method="get">,
 * window.open(), or inside an embedded iframe like HyCanvas) can open the PDF
 * fullscreen without any back/close navigation or fail to trigger a download.
 *
 * On affected Apple platforms this helper intercepts PDF navigations/downloads,
 * fetches the PDF as a Blob, and:
 * - On iOS/iPadOS standalone PWA: opens the native Share Sheet (Save to Files),
 *   falling back to an in-app PDF.js viewer overlay with Back/Close + Download
 *   buttons if Share Sheet activation is unavailable or expired.
 * - On iOS/iPadOS Safari & macOS Safari: triggers a Blob <a download> so the
 *   file is properly downloaded without replacing the current view.
 */
(function (global) {
    'use strict';

    var INTERNAL_ATTR = 'data-apple-pdf-internal';
    var HOOKED_WIN_FLAG = '__prismateamsApplePdfHooked';
    var ACTIVE_OVERLAY_ID = 'prismateamsApplePdfOverlay';

    function getUserAgent() {
        return (global.navigator && global.navigator.userAgent) || '';
    }

    function isIosOrIpadOs() {
        var ua = getUserAgent();
        var isClassicIos = /iPad|iPhone|iPod/.test(ua);
        var isIpadOsDesktop = /Macintosh/.test(ua) && ((global.navigator && global.navigator.maxTouchPoints) || 0) > 1;
        return isClassicIos || isIpadOsDesktop;
    }

    function isStandalonePwa() {
        try {
            if (global.matchMedia && global.matchMedia('(display-mode: standalone)').matches) {
                return true;
            }
        } catch (_) {}
        return Boolean(global.navigator && global.navigator.standalone === true);
    }

    function isMacSafariOrStandalone() {
        var ua = getUserAgent();
        if (!/Macintosh/.test(ua) || ((global.navigator && global.navigator.maxTouchPoints) || 0) > 1) {
            return false;
        }
        var isSafari = /Safari/.test(ua) && !/Chrome|Chromium|CriOS|Edg|OPR|Firefox|FxiOS/.test(ua);
        return isSafari || isStandalonePwa();
    }

    function isApplePdfPlatform() {
        return isIosOrIpadOs() || isMacSafariOrStandalone();
    }

    function getI18n() {
        var src = global.PRISMATEAMS_PDF_I18N || {};
        var common = (global.PRISMATEAMS_I18N && global.PRISMATEAMS_I18N.common) || {};
        return {
            back: src.back || common.back || 'Zurück',
            close: src.close || common.close || 'Schließen',
            download: src.download || 'Herunterladen',
            loading: src.pdf_loading || 'PDF wird geladen…',
            error: src.pdf_error || 'PDF konnte nicht angezeigt werden.'
        };
    }

    function isSameOriginUrl(urlStr) {
        if (!urlStr) return false;
        if (urlStr.indexOf('blob:') === 0) return true;
        try {
            var parsed = new URL(urlStr, global.location.href);
            return parsed.origin === global.location.origin;
        } catch (_) {
            return false;
        }
    }

    function isPdfUrl(urlStr, downloadAttr) {
        if (!urlStr) return false;
        var dl = String(downloadAttr || '').trim().toLowerCase();
        if (dl && /\.pdf$/.test(dl)) {
            return true;
        }
        if (urlStr.indexOf('blob:') === 0) {
            return false;
        }
        try {
            var parsed = new URL(urlStr, global.location.href);
            if (parsed.origin !== global.location.origin) {
                return false;
            }
            var path = parsed.pathname.toLowerCase();
            var search = parsed.search.toLowerCase();

            // Exclude HTML settings pages that happen to contain /pdf/ in their route
            if (path.indexOf('/settings/admin/modules/pdf') !== -1) {
                return false;
            }
            if (/\.pdf$/.test(path)) {
                return true;
            }
            if (/\/pdf(\/|$)/.test(path) || /[-_]pdf(\/|$)/.test(path)) {
                return true;
            }
            if (/[?&]format=pdf(&|$)/.test(search)) {
                return true;
            }
        } catch (_) {
            return false;
        }
        return false;
    }

    function parseFilenameFromDisposition(headerVal) {
        if (!headerVal) return '';
        var utf8Match = /filename\*=UTF-8''([^;\n]+)/i.exec(headerVal);
        if (utf8Match && utf8Match[1]) {
            try {
                return decodeURIComponent(utf8Match[1].trim().replace(/^["']|["']$/g, ''));
            } catch (_) {}
        }
        var asciiMatch = /filename=["']?([^"';\n]+)["']?/i.exec(headerVal);
        if (asciiMatch && asciiMatch[1]) {
            return asciiMatch[1].trim();
        }
        return '';
    }

    function ensurePdfFilename(name, urlStr) {
        var candidate = String(name || '').trim();
        if (!candidate && urlStr && urlStr.indexOf('blob:') !== 0) {
            try {
                var parsed = new URL(urlStr, global.location.href);
                var seg = parsed.pathname.split('/').filter(Boolean).pop() || '';
                if (seg && seg.toLowerCase() !== 'pdf') {
                    candidate = decodeURIComponent(seg);
                }
            } catch (_) {}
        }
        if (!candidate) {
            candidate = 'document.pdf';
        }
        if (!/\.pdf$/i.test(candidate)) {
            candidate += '.pdf';
        }
        return candidate;
    }

    function triggerBlobAnchorDownload(blob, filename, forceOctetStream) {
        var downloadBlob = (forceOctetStream && blob && blob.type !== 'application/octet-stream')
            ? new Blob([blob], { type: 'application/octet-stream' })
            : blob;
        var blobUrl = URL.createObjectURL(downloadBlob);
        var a = document.createElement('a');
        a.href = blobUrl;
        a.download = filename;
        a.rel = 'noopener';
        a.style.display = 'none';
        a.setAttribute(INTERNAL_ATTR, '1');
        document.body.appendChild(a);
        a.click();
        global.setTimeout(function () {
            if (a.parentNode) a.parentNode.removeChild(a);
            try { URL.revokeObjectURL(blobUrl); } catch (_) {}
        }, 60000);
    }

    function canSharePdfFile(blob, filename) {
        if (!global.navigator || typeof global.navigator.share !== 'function') {
            return false;
        }
        try {
            var file = new File([blob], filename, { type: 'application/pdf' });
            if (typeof global.navigator.canShare === 'function') {
                return global.navigator.canShare({ files: [file] });
            }
            return true;
        } catch (_) {
            return false;
        }
    }

    function sharePdfFile(blob, filename) {
        var file = new File([blob], filename, { type: 'application/pdf' });
        return global.navigator.share({
            files: [file],
            title: filename
        });
    }

    function ensurePdfEmbedLoaded() {
        var promises = [];
        if (!document.querySelector('link[href*="/static/css/pdf-embed.css"]')) {
            var link = document.createElement('link');
            link.rel = 'stylesheet';
            link.href = '/static/css/pdf-embed.css?v=20261218';
            document.head.appendChild(link);
        }
        if (!global.PortalPdfEmbed) {
            promises.push(new Promise(function (resolve, reject) {
                var script = document.createElement('script');
                script.src = '/static/js/pdf-embed.js';
                script.async = true;
                script.onload = resolve;
                script.onerror = reject;
                document.head.appendChild(script);
            }));
        }
        return Promise.all(promises);
    }

    function escapeHtml(value) {
        return String(value == null ? '' : value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }

    var overlayKeyHandler = null;

    function closePdfOverlay() {
        if (overlayKeyHandler) {
            document.removeEventListener('keydown', overlayKeyHandler, true);
            overlayKeyHandler = null;
        }
        var existing = document.getElementById(ACTIVE_OVERLAY_ID);
        if (!existing) return;
        var container = existing.querySelector('[data-apple-pdf-mount]');
        if (container && global.PortalPdfEmbed && typeof global.PortalPdfEmbed.unmount === 'function') {
            global.PortalPdfEmbed.unmount(container);
        }
        var blobUrl = existing.getAttribute('data-blob-url');
        if (blobUrl) {
            try { URL.revokeObjectURL(blobUrl); } catch (_) {}
        }
        existing.remove();
    }

    function openInAppPdfOverlay(pdfBlob, filename) {
        closePdfOverlay();
        var i18n = getI18n();
        var blobUrl = URL.createObjectURL(pdfBlob);

        var overlay = document.createElement('div');
        overlay.id = ACTIVE_OVERLAY_ID;
        overlay.setAttribute('role', 'dialog');
        overlay.setAttribute('aria-modal', 'true');
        overlay.setAttribute('aria-label', filename);
        overlay.setAttribute('data-blob-url', blobUrl);
        overlay.style.cssText = [
            'position: fixed',
            'inset: 0',
            'z-index: 2050',
            'display: flex',
            'flex-direction: column',
            'background: rgba(10, 12, 16, 0.78)',
            'backdrop-filter: blur(6px)',
            '-webkit-backdrop-filter: blur(6px)',
            'color: var(--bs-body-color)',
            'padding-top: env(safe-area-inset-top, 0px)',
            'padding-bottom: env(safe-area-inset-bottom, 0px)'
        ].join(';');

        overlay.innerHTML =
            '<div class="d-flex align-items-center justify-content-between gap-2 px-3 py-2 border-bottom" style="flex:0 0 auto;background:var(--bs-body-bg);border-color:var(--bs-border-color);">' +
            '  <button type="button" class="btn btn-sm mod-pill-btn mod-pill-btn--outline-muted" data-apple-pdf-close>' +
            '    <i class="bi bi-arrow-left me-1" aria-hidden="true"></i>' + escapeHtml(i18n.back) +
            '  </button>' +
            '  <div class="text-truncate fw-semibold small flex-grow-1 text-center">' + escapeHtml(filename) + '</div>' +
            '  <button type="button" class="btn btn-sm btn-accent mod-pill-btn" data-apple-pdf-save>' +
            '    <i class="bi bi-download me-1" aria-hidden="true"></i>' + escapeHtml(i18n.download) +
            '  </button>' +
            '</div>' +
            '<div class="flex-grow-1 position-relative" style="min-height:0;overflow:auto;background:transparent;" data-apple-pdf-mount ' +
            '  data-pdf-url="' + escapeHtml(blobUrl) + '" ' +
            '  data-download-url="' + escapeHtml(blobUrl) + '" ' +
            '  data-loading="' + escapeHtml(i18n.loading) + '" ' +
            '  data-error="' + escapeHtml(i18n.error) + '" ' +
            '  data-download-label="' + escapeHtml(i18n.download) + '">' +
            '</div>';

        document.body.appendChild(overlay);

        var closeBtn = overlay.querySelector('[data-apple-pdf-close]');
        var saveBtn = overlay.querySelector('[data-apple-pdf-save]');
        var mountEl = overlay.querySelector('[data-apple-pdf-mount]');

        if (closeBtn) {
            closeBtn.addEventListener('click', closePdfOverlay);
        }
        overlayKeyHandler = function (e) {
            if (e.key === 'Escape') {
                e.preventDefault();
                e.stopPropagation();
                closePdfOverlay();
            }
        };
        document.addEventListener('keydown', overlayKeyHandler, true);
        if (saveBtn) {
            saveBtn.addEventListener('click', function () {
                if (isIosOrIpadOs() && canSharePdfFile(pdfBlob, filename)) {
                    sharePdfFile(pdfBlob, filename).catch(function (err) {
                        if (err && err.name === 'AbortError') return;
                        triggerBlobAnchorDownload(pdfBlob, filename, true);
                    });
                } else {
                    triggerBlobAnchorDownload(pdfBlob, filename, isIosOrIpadOs());
                }
            });
        }

        ensurePdfEmbedLoaded().then(function () {
            if (global.PortalPdfEmbed && typeof global.PortalPdfEmbed.mount === 'function') {
                global.PortalPdfEmbed.mount(mountEl);
            }
        }).catch(function () {});
    }

    function deliverPdfBlob(blob, filename, mode) {
        var pdfBlob = blob.type === 'application/pdf'
            ? blob
            : new Blob([blob], { type: 'application/pdf' });

        if (isIosOrIpadOs() && isStandalonePwa()) {
            if (canSharePdfFile(pdfBlob, filename)) {
                return sharePdfFile(pdfBlob, filename).catch(function (err) {
                    if (err && err.name === 'AbortError') return;
                    openInAppPdfOverlay(pdfBlob, filename);
                });
            }
            openInAppPdfOverlay(pdfBlob, filename);
            return Promise.resolve();
        }

        if (mode === 'view' && !isApplePdfPlatform()) {
            openInAppPdfOverlay(pdfBlob, filename);
            return Promise.resolve();
        }

        triggerBlobAnchorDownload(pdfBlob, filename, mode !== 'view' && isIosOrIpadOs());
        return Promise.resolve();
    }

    function isDownloadPath(urlStr) {
        try {
            var parsed = new URL(urlStr, global.location.href);
            return /\/download(\/|$)/i.test(parsed.pathname) || /[?&]download=1(&|$)/i.test(parsed.search);
        } catch (_) {
            return false;
        }
    }

    function isPdfContentType(ct) {
        if (!ct) return true;
        return ct.indexOf('application/pdf') !== -1 || ct.indexOf('application/octet-stream') !== -1;
    }

    function handlePdfUrl(url, suggestedFilename, fallbackNav, mode) {
        if (!url) return Promise.resolve(false);
        var effectiveMode = mode || 'download';
        return fetch(url, { credentials: 'same-origin' })
            .then(function (resp) {
                if (!resp.ok) {
                    throw new Error('HTTP ' + resp.status);
                }
                var ct = (resp.headers.get('Content-Type') || '').toLowerCase();
                if (ct.indexOf('text/html') !== -1 || (effectiveMode === 'view' && !isPdfContentType(ct))) {
                    // Session expired, HTML page, or non-PDF asset: let normal navigation handle it
                    if (typeof fallbackNav === 'function') {
                        fallbackNav();
                    } else {
                        global.location.assign(url);
                    }
                    return null;
                }
                var disp = resp.headers.get('Content-Disposition') || '';
                var headerName = parseFilenameFromDisposition(disp);
                var finalName = ensurePdfFilename(headerName || suggestedFilename, url);
                return resp.blob().then(function (blob) {
                    if (url.indexOf('blob:') === 0 && blob.type && blob.type !== 'application/pdf' && blob.type !== 'application/octet-stream') {
                        if (typeof fallbackNav === 'function') fallbackNav();
                        return false;
                    }
                    return deliverPdfBlob(blob, finalName, effectiveMode).then(function () { return true; });
                });
            })
            .catch(function () {
                if (typeof fallbackNav === 'function') {
                    fallbackNav();
                } else {
                    global.location.assign(url);
                }
                return false;
            });
    }

    function attachWindowHooks(win) {
        if (!win || win[HOOKED_WIN_FLAG]) return;
        win[HOOKED_WIN_FLAG] = true;

        var doc = win.document;
        if (!doc) return;

        // 1. Intercept <a> clicks in DOM (bubble phase so element-level handlers like _ts run first)
        doc.addEventListener('click', function (e) {
            if (e.defaultPrevented) return;
            if (e.button && e.button !== 0) return;
            if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;

            var target = e.target && e.target.closest ? e.target.closest('a[href]') : null;
            if (!target) return;
            if (target.hasAttribute(INTERNAL_ATTR) || target.hasAttribute('data-no-apple-pdf-intercept') || target.hasAttribute('data-no-pdf-intercept')) return;

            var href = target.href;
            var dlAttr = target.getAttribute('download');
            var explicitPdf = target.hasAttribute('data-pdf-download')
                || target.hasAttribute('data-duty-pdf-link')
                || target.hasAttribute('data-pdf-view');

            if (!explicitPdf && !isPdfUrl(href, dlAttr)) return;
            if (!isSameOriginUrl(href)) return;

            var explicitView = target.hasAttribute('data-pdf-view');
            var hasDownloadIntent = !explicitView && (
                target.hasAttribute('download')
                || target.hasAttribute('data-pdf-download')
                || target.hasAttribute('data-duty-pdf-link')
                || isDownloadPath(href)
            );
            var mode = hasDownloadIntent ? 'download' : 'view';
            // In normal browsers (including iPadOS/iOS/macOS Safari, non-PWA),
            // let same-origin HTTP(S) download links use the native browser
            // download flow so Content-Disposition: attachment triggers Safari's
            // native Download prompt instead of opening a blob: PDF inline.
            if (mode === 'download' && !(isIosOrIpadOs() && isStandalonePwa()) && href.indexOf('blob:') !== 0) {
                return;
            }
            e.preventDefault();
            handlePdfUrl(href, dlAttr, function () {
                win.location.assign(href);
            }, mode);
        }, false);

        // 2. Intercept GET <form> submissions targeting a PDF endpoint (e.g. duty_roster private PDF)
        doc.addEventListener('submit', function (e) {
            if (e.defaultPrevented) return;
            var form = e.target;
            if (!form || form.tagName !== 'FORM') return;
            if (form.hasAttribute('data-no-apple-pdf-intercept')) return;

            var method = (form.getAttribute('method') || 'get').toLowerCase();
            if (method !== 'get') return;

            var action = form.getAttribute('action') || win.location.href;
            if (!isPdfUrl(action, null)) return;
            if (!(isIosOrIpadOs() && isStandalonePwa())) return;

            e.preventDefault();
            var urlObj = new URL(action, win.location.href);
            var formData = new FormData(form);
            formData.forEach(function (val, key) {
                urlObj.searchParams.set(key, String(val));
            });
            handlePdfUrl(urlObj.toString(), null, function () {
                form.submit();
            }, 'download');
        }, false);

        // 3. Intercept programmatic anchor.click() (e.g. React/Next.js/HyCanvas unattached <a download>)
        if (win.HTMLAnchorElement && win.HTMLAnchorElement.prototype) {
            var origAnchorClick = win.HTMLAnchorElement.prototype.click;
            win.HTMLAnchorElement.prototype.click = function () {
                if (!this.hasAttribute(INTERNAL_ATTR) && !this.hasAttribute('data-no-apple-pdf-intercept')) {
                    var href = this.href;
                    var dlAttr = this.getAttribute('download');
                    if (href && isSameOriginUrl(href) && (isPdfUrl(href, dlAttr) || (href.indexOf('blob:') === 0 && /\.pdf$/i.test(dlAttr || '')))) {
                        var isBlobHref = href.indexOf('blob:') === 0;
                        if (!isBlobHref && !(isIosOrIpadOs() && isStandalonePwa())) {
                            return origAnchorClick.apply(this, arguments);
                        }
                        var self = this;
                        handlePdfUrl(href, dlAttr, function () {
                            origAnchorClick.call(self);
                        }, 'download');
                        return;
                    }
                }
                return origAnchorClick.apply(this, arguments);
            };
        }

        // 4. Intercept window.open(url, ...) for PDF URLs or PDF blobs
        if (typeof win.open === 'function') {
            var origOpen = win.open;
            win.open = function (url, target, features) {
                if (url && typeof url === 'string' && isSameOriginUrl(url)) {
                    if (isPdfUrl(url, null)) {
                        var openMode = isDownloadPath(url) ? 'download' : 'view';
                        if (openMode === 'download' && !(isIosOrIpadOs() && isStandalonePwa())) {
                            return origOpen.apply(this, arguments);
                        }
                        handlePdfUrl(url, null, function () {
                            origOpen.call(win, url, target, features);
                        }, openMode);
                        return null;
                    }
                    if (url.indexOf('blob:') === 0) {
                        handlePdfUrl(url, null, function () {
                            origOpen.call(win, url, target, features);
                        }, 'download');
                        return null;
                    }
                }
                return origOpen.apply(this, arguments);
            };
        }
    }

    function hookCanvasIframes() {
        var frames = document.querySelectorAll('iframe.canvas-embed-frame, iframe.canvas-editor-frame');
        Array.prototype.forEach.call(frames, function (frame) {
            function tryHook() {
                try {
                    if (frame.contentWindow && frame.contentWindow.location && frame.contentWindow.location.origin === global.location.origin) {
                        attachWindowHooks(frame.contentWindow);
                    }
                } catch (_) {
                    // Cross-origin iframe; ignore safely
                }
            }
            if (!frame.dataset.applePdfLoadBound) {
                frame.dataset.applePdfLoadBound = '1';
                frame.addEventListener('load', tryHook);
            }
            tryHook();
        });
    }

    global.PortalApplePdf = {
        isApplePdfPlatform: isApplePdfPlatform,
        isIosOrIpadOs: isIosOrIpadOs,
        isStandalonePwa: isStandalonePwa,
        isPdfUrl: isPdfUrl,
        handlePdfUrl: handlePdfUrl,
        closeOverlay: closePdfOverlay
    };

    attachWindowHooks(global);
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', hookCanvasIframes);
    } else {
        hookCanvasIframes();
    }
})(window);
