/**
 * Embedded PDF viewer (PDF.js) — unified across all platforms (Desktop & Mobile).
 *
 * Layout: scroll container (root) wraps a zoom layer (transform only when zoomed).
 * At 1x: native vertical scroll through pages. Pinch/double-tap/Ctrl+wheel zoom
 * stays inside the PDF pane so the portal header never scales.
 */
(function (global) {
    'use strict';

    var PDFJS_VERSION = '3.11.174';
    var PDFJS_BASE = '/static/vendor/pdfjs';
    var loadPromise = null;

    function isAppleMobileOrTablet() {
        var ua = (global.navigator && global.navigator.userAgent) || '';
        return /iPad|iPhone|iPod/.test(ua)
            || (/Macintosh/.test(ua) && ((global.navigator && global.navigator.maxTouchPoints) || 0) > 1);
    }

    function isDesktopNativePdf() {
        // Always use PDF.js across all operating systems and browsers for
        // consistent rendering, CSP compatibility, and download behavior.
        return false;
    }

    function loadPdfJs() {
        if (global.pdfjsLib) {
            return Promise.resolve(global.pdfjsLib);
        }
        if (loadPromise) {
            return loadPromise;
        }
        loadPromise = new Promise(function (resolve, reject) {
            var script = document.createElement('script');
            script.src = PDFJS_BASE + '/pdf.min.js';
            script.async = true;
            script.onload = function () {
                if (!global.pdfjsLib) {
                    loadPromise = null;
                    reject(new Error('pdfjsLib missing after load'));
                    return;
                }
                global.pdfjsLib.GlobalWorkerOptions.workerSrc =
                    PDFJS_BASE + '/pdf.worker.min.js';
                resolve(global.pdfjsLib);
            };
            script.onerror = function () {
                loadPromise = null;
                reject(new Error('Failed to load PDF.js'));
            };
            document.head.appendChild(script);
        });
        return loadPromise;
    }

    function openPdfWithWorkerFallback(pdfjsLib, source) {
        if (source && source.data) {
            var buf = source.data;
            return pdfjsLib.getDocument({ data: new Uint8Array(buf.slice(0)) }).promise.catch(function () {
                return pdfjsLib.getDocument({ data: new Uint8Array(buf), disableWorker: true }).promise;
            });
        }
        return pdfjsLib.getDocument(source).promise.catch(function () {
            var fallbackSource = Object.assign({}, source, { disableWorker: true });
            return pdfjsLib.getDocument(fallbackSource).promise;
        });
    }

    function loadPdfDocument(pdfjsLib, url) {
        if (typeof global.fetch !== 'function') {
            return openPdfWithWorkerFallback(pdfjsLib, {
                url: url,
                withCredentials: true
            });
        }
        return global.fetch(url, { credentials: 'same-origin' })
            .then(function (resp) {
                if (!resp.ok) {
                    var httpErr = new Error('HTTP ' + resp.status);
                    httpErr.isHttpOrFormatError = true;
                    throw httpErr;
                }
                var ct = (resp.headers.get('Content-Type') || '').toLowerCase();
                if (ct.indexOf('text/html') !== -1) {
                    var htmlErr = new Error('Unexpected HTML response for PDF');
                    htmlErr.isHttpOrFormatError = true;
                    throw htmlErr;
                }
                return resp.arrayBuffer();
            })
            .then(function (buf) {
                return openPdfWithWorkerFallback(pdfjsLib, { data: buf });
            })
            .catch(function (err) {
                if (err && err.isHttpOrFormatError) {
                    throw err;
                }
                return openPdfWithWorkerFallback(pdfjsLib, {
                    url: url,
                    withCredentials: true
                });
            });
    }

    function escapeHtml(value) {
        return String(value == null ? '' : value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }

    function setStatus(root, html, isError) {
        var status = root.querySelector('.pdf-embed-status');
        if (!status) return;
        status.classList.toggle('pdf-embed-status--error', !!isError);
        status.innerHTML = html;
        status.hidden = !html;
    }

    function pagePlaceholder(pageNum) {
        var wrap = document.createElement('div');
        wrap.className = 'pdf-embed-page';
        wrap.dataset.page = String(pageNum);
        wrap.setAttribute('aria-label', 'Seite ' + pageNum);
        var canvas = document.createElement('canvas');
        canvas.className = 'pdf-embed-canvas';
        wrap.appendChild(canvas);
        return wrap;
    }

    function isTouchDevice() {
        return ('ontouchstart' in global)
            || ((global.navigator && global.navigator.maxTouchPoints) || 0) > 0;
    }

    function lockViewportForPdfZoom() {
        if (!isTouchDevice()) return;
        var meta = document.querySelector('meta[name="viewport"]');
        if (!meta) return;
        if (meta.dataset.pdfEmbedPrev === undefined) {
            meta.dataset.pdfEmbedPrev = meta.getAttribute('content') || '';
        }
        meta.setAttribute(
            'content',
            'width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover'
        );
    }

    function restoreViewportAfterPdfZoom() {
        var meta = document.querySelector('meta[name="viewport"]');
        if (!meta || meta.dataset.pdfEmbedPrev === undefined) return;
        meta.setAttribute('content', meta.dataset.pdfEmbedPrev);
        delete meta.dataset.pdfEmbedPrev;
    }

    /**
     * Pinch + double-tap zoom + momentum-pan on the zoom layer.
     *
     * Koordinatensystem:
     *   tx/ty sind Verschiebungen im CSS-Koordinatensystem des Scrollers
     *   (ohne scrollTop), d.h. der Zoom-Ursprung wird immer relativ zur
     *   sichtbaren Viewport-Position des Fingers berechnet.
     *
     * Beim 1x-Zoom: natives Scroll bleibt komplett unangetastet.
     * Beim Pinch:   sofort preventDefault — kein gleichzeitiges Scrollen.
     * Im Zoom-Modus (1x+): Pan per transform + Momentum (Fling) nach
     *   Finger-Abheben, damit schnelles Wischen natürlich weiterfährt.
     */
    function enableContainedZoom(scroller, zoomLayer) {
        var MIN = 1;
        var MAX = 4;
        var scale = 1;
        var tx = 0;
        var ty = 0;

        var pointers = Object.create(null);
        var pinch = null;
        var pan = null;
        var scrollPan = null;
        var dragTimer = null;
        var moved = false;
        var didPinch = false;
        var pinchActive = false;
        var lastTapTime = 0;
        var lastTapX = 0;
        var lastTapY = 0;

        // Momentum / Fling
        var flingRaf = null;
        var flingVx = 0;
        var flingVy = 0;
        var FLING_FRICTION = 0.88;
        var FLING_MIN = 0.4;

        function isZoomed() { return scale > 1.01; }

        function emitZoom() {
            try {
                scroller.dispatchEvent(new CustomEvent('pdfembed:zoom', {
                    detail: { scale: scale }
                }));
            } catch (_) {}
        }

        function applyTransform() {
            if (!isZoomed()) {
                zoomLayer.style.transform = '';
                scroller.classList.remove('pdf-embed--zoomed');
                emitZoom();
                return;
            }
            zoomLayer.style.transform =
                'translate(' + tx + 'px, ' + ty + 'px) scale(' + scale + ')';
            scroller.classList.add('pdf-embed--zoomed');
            emitZoom();
        }

        function clampPan() {
            if (!isZoomed()) { tx = 0; ty = 0; return; }
            var rect = scroller.getBoundingClientRect();
            var contentW = zoomLayer.offsetWidth  || zoomLayer.scrollWidth;
            var contentH = zoomLayer.offsetHeight || zoomLayer.scrollHeight;
            var scaledW = contentW * scale;
            var scaledH = contentH * scale;
            // transform-origin ist 0 0, d.h. tx/ty verschieben ab der oberen linken Ecke.
            // tx darf maximal 0 sein (kein Überhang links) und minimal (rect.width - scaledW).
            // Wenn scaledW < rect.width → zentrieren
            if (scaledW <= rect.width) {
                tx = (rect.width - scaledW) / 2;
            } else {
                tx = Math.min(0, Math.max(rect.width - scaledW, tx));
            }
            if (scaledH <= rect.height) {
                ty = (rect.height - scaledH) / 2;
            } else {
                ty = Math.min(0, Math.max(rect.height - scaledH, ty));
            }
        }

        function stopFling() {
            if (flingRaf) { cancelAnimationFrame(flingRaf); flingRaf = null; }
            flingVx = 0;
            flingVy = 0;
        }

        function startFling() {
            if (!isZoomed()) return;
            if (Math.abs(flingVx) < FLING_MIN && Math.abs(flingVy) < FLING_MIN) return;
            function step() {
                flingVx *= FLING_FRICTION;
                flingVy *= FLING_FRICTION;
                tx += flingVx;
                ty += flingVy;
                clampPan();
                applyTransform();
                if (Math.abs(flingVx) > FLING_MIN || Math.abs(flingVy) > FLING_MIN) {
                    flingRaf = requestAnimationFrame(step);
                } else {
                    flingRaf = null;
                }
            }
            flingRaf = requestAnimationFrame(step);
        }

        function pointerList() {
            return Object.keys(pointers).map(function (id) { return pointers[id]; });
        }

        function dist(a, b) {
            var dx = a.x - b.x; var dy = a.y - b.y;
            return Math.sqrt(dx * dx + dy * dy);
        }

        /**
         * Zoom um einen Bildschirmpunkt herum.
         * clientX/Y: Viewport-Koordinaten des Fingers.
         * transform-origin ist 0 0 → Formel:
         *   neues tx = finger_im_scroller - inhaltspunkt * nextScale
         *
         * scrollTop wird eingerechnet: vor dem ersten Zoom ist overflow:auto
         * und der Scroller kann gescrollt sein. Danach ist overflow:hidden
         * und scrollTop = 0. Deshalb wird scrollTop nur berücksichtigt wenn
         * der Scale-Wechsel von 1x auf >1x passiert (baseTy == 0 und scrollTop > 0).
         */
        function setScaleAround(clientX, clientY, nextScale, baseScale, baseTx, baseTy) {
            nextScale = Math.max(MIN, Math.min(MAX, nextScale));
            var rect = scroller.getBoundingClientRect();
            var fx = clientX - rect.left;
            // Beim Übergang 1x → gezoomt: scrollTop einrechnen damit der
            // sichtbare Fingerpunkt korrekt gemappt wird.
            // Im gezoomten Zustand ist scrollTop bereits 0 (overflow:hidden).
            var scrollOffset = (baseScale <= 1.01) ? scroller.scrollTop : 0;
            var fy = clientY - rect.top + scrollOffset;
            // Inhaltspunkt unter dem Finger im unscalierten Raum
            var contentX = (fx - baseTx) / baseScale;
            var contentY = (fy - baseTy) / baseScale;
            tx = fx - contentX * nextScale;
            ty = fy - contentY * nextScale;
            scale = nextScale;
            if (!isZoomed()) {
                scale = 1; tx = 0; ty = 0;
            } else {
                clampPan();
            }
            applyTransform();
        }

        // ── Pointer-Events ─────────────────────────────────────────────────

        scroller.addEventListener('pointerdown', function (e) {
            if (e.pointerType === 'mouse' && e.button !== 0) return;
            stopFling();
            pointers[e.pointerId] = { x: e.clientX, y: e.clientY };
            moved = false;

            var pts = pointerList();
            if (pts.length === 2) {
                e.preventDefault();
                didPinch = true;
                pinchActive = true;
                pan = null;
                pinch = {
                    startDist: dist(pts[0], pts[1]) || 1,
                    startScale: scale,
                    startTx: tx,
                    startTy: ty,
                    originX: (pts[0].x + pts[1].x) / 2,
                    originY: (pts[0].y + pts[1].y) / 2
                };
                try { scroller.setPointerCapture(e.pointerId); } catch (_) {}
            } else if (pts.length === 1 && isZoomed()) {
                pan = { x: e.clientX, y: e.clientY, t: Date.now(), vx: 0, vy: 0 };
                scroller.classList.add('pdf-embed--grabbing');
                try { scroller.setPointerCapture(e.pointerId); } catch (_) {}
            } else if (pts.length === 1 && e.pointerType === 'mouse' &&
                       (scroller.scrollHeight > scroller.clientHeight || scroller.scrollWidth > scroller.clientWidth)) {
                scrollPan = { x: e.clientX, y: e.clientY };
                scroller.classList.add('pdf-embed--grabbing');
                try { scroller.setPointerCapture(e.pointerId); } catch (_) {}
            }
            // 1x + 1 Finger → natives Scrollen erlaubt
        }, { passive: false });

        scroller.addEventListener('pointermove', function (e) {
            if (!pointers[e.pointerId]) return;
            var prev = pointers[e.pointerId];
            var dx = e.clientX - prev.x;
            var dy = e.clientY - prev.y;
            if (Math.abs(dx) > 3 || Math.abs(dy) > 3) moved = true;
            pointers[e.pointerId] = { x: e.clientX, y: e.clientY };
            var pts = pointerList();

            if (pinch && pts.length >= 2) {
                e.preventDefault();
                var d = dist(pts[0], pts[1]);
                var midX = (pts[0].x + pts[1].x) / 2;
                var midY = (pts[0].y + pts[1].y) / 2;
                var next = pinch.startScale * (d / pinch.startDist);
                // Zoom: Ursprung = Startmittelpunkt der Finger (konstant),
                // dann Versatz durch Mittelpunkt-Wanderung dazuaddieren
                setScaleAround(
                    pinch.originX, pinch.originY,
                    next,
                    pinch.startScale, pinch.startTx, pinch.startTy
                );
                // Mittelpunktversatz (Translation der Finger) einrechnen
                tx += midX - pinch.originX;
                ty += midY - pinch.originY;
                clampPan();
                applyTransform();
            } else if (pan && pts.length === 1 && isZoomed()) {
                e.preventDefault();
                var now = Date.now();
                var dt = Math.max(1, now - pan.t);
                // Geschwindigkeit für Fling-Berechnung tracken (exponentieller Glättung)
                pan.vx = (pan.vx * 0.6) + (dx / dt * 16 * 0.4);
                pan.vy = (pan.vy * 0.6) + (dy / dt * 16 * 0.4);
                pan.t = now;
                tx += dx;
                ty += dy;
                pan.x = e.clientX;
                pan.y = e.clientY;
                clampPan();
                applyTransform();
            } else if (scrollPan && pts.length === 1 && !isZoomed()) {
                e.preventDefault();
                scroller.scrollTop -= dy;
                scroller.scrollLeft -= dx;
                scrollPan.x = e.clientX;
                scrollPan.y = e.clientY;
            }
        }, { passive: false });

        function onPointerEnd(e) {
            var wasInPointers = !!pointers[e.pointerId];
            delete pointers[e.pointerId];
            var pts = pointerList();

            if (pts.length < 2) pinch = null;
            if (pts.length === 0) {
                pinchActive = false;
                scroller.classList.remove('pdf-embed--grabbing');
            }

            if (moved) {
                scroller.dataset.pdfEmbedJustDragged = '1';
                clearTimeout(dragTimer);
                dragTimer = setTimeout(function () {
                    delete scroller.dataset.pdfEmbedJustDragged;
                }, 220);
            }

            if (pts.length === 1 && isZoomed()) {
                pan = { x: pts[0].x, y: pts[0].y, t: Date.now(), vx: 0, vy: 0 };
                scrollPan = null;
            } else if (pts.length === 0) {
                // Fling starten wenn der letzte Pan-Finger gehoben wird
                if (pan && isZoomed()) {
                    flingVx = pan.vx;
                    flingVy = pan.vy;
                    startFling();
                }
                pan = null;
                scrollPan = null;
            }

            if (!wasInPointers) return;
            if (e.pointerType === 'mouse') return;
            if (pts.length > 0) return;
            if (didPinch) { didPinch = false; return; }
            if (moved) return;

            // Double-tap
            var now = Date.now();
            var dt = now - lastTapTime;
            var ddx = Math.abs(e.clientX - lastTapX);
            var ddy = Math.abs(e.clientY - lastTapY);
            if (dt < 280 && ddx < 28 && ddy < 28) {
                e.preventDefault();
                if (scale > 1.2) {
                    scale = 1; tx = 0; ty = 0;
                    applyTransform();
                } else {
                    setScaleAround(e.clientX, e.clientY, 2.5, scale, tx, ty);
                }
                lastTapTime = 0;
            } else {
                lastTapTime = now;
                lastTapX = e.clientX;
                lastTapY = e.clientY;
            }
        }

        scroller.addEventListener('pointerup', onPointerEnd);
        scroller.addEventListener('pointercancel', onPointerEnd);

        // ── Touch-Events: Pinch/Zoom-Scroll-Konflikte blockieren ───────────
        // iOS Safari leitet Scroll schon beim touchstart ein → sofort stoppen
        scroller.addEventListener('touchstart', function (e) {
            if (e.touches.length >= 2) e.preventDefault();
        }, { passive: false });

        scroller.addEventListener('gesturestart', function (e) { e.preventDefault(); });
        scroller.addEventListener('gesturechange', function (e) { e.preventDefault(); });

        scroller.addEventListener('touchmove', function (e) {
            if (e.touches.length >= 2 || pinchActive || isZoomed()) {
                e.preventDefault();
            }
        }, { passive: false });

        // ── Trackpad-Pinch-Zoom & Wheel-Pan (Desktop) ──────────────────────
        scroller.addEventListener('wheel', function (e) {
            if (e.ctrlKey || e.metaKey) {
                e.preventDefault();
                var factor = e.deltaY < 0 ? 1.08 : 1 / 1.08;
                setScaleAround(e.clientX, e.clientY, scale * factor, scale, tx, ty);
                return;
            }
            if (isZoomed()) {
                e.preventDefault();
                tx -= e.deltaX;
                ty -= e.deltaY;
                clampPan();
                applyTransform();
            }
        }, { passive: false });

        applyTransform();

        function zoomToCenter(nextScale) {
            stopFling();
            var rect = scroller.getBoundingClientRect();
            var cx = rect.left + rect.width / 2;
            var cy = rect.top + rect.height / 2;
            setScaleAround(cx, cy, nextScale, scale, tx, ty);
        }

        scroller._pdfEmbedZoomCtrl = {
            getScale: function () { return scale; },
            setScale: function (next) { zoomToCenter(next); },
            zoomIn: function () { zoomToCenter(Math.min(MAX, scale + 0.25)); },
            zoomOut: function () { zoomToCenter(Math.max(MIN, scale - 0.25)); },
            reset: function () {
                stopFling();
                scale = 1;
                tx = 0;
                ty = 0;
                applyTransform();
            }
        };
    }

    function mountNativeIframe(root) {
        var url = root.getAttribute('data-pdf-url');
        var title = root.getAttribute('aria-label') || 'PDF Viewer';
        if (!url) return;
        root.classList.add('file-viewer-pdf-native');
        root.classList.remove('file-viewer-pdf-embed');
        root.innerHTML =
            '<iframe class="file-viewer-pdf-frame" src="' + escapeHtml(url) +
            '#view=FitH" title="' + escapeHtml(title) + '" allowfullscreen></iframe>';
    }

    function mountPdfJs(root) {
        var url = root.getAttribute('data-pdf-url');
        var downloadUrl = root.getAttribute('data-download-url') || url;
        var loadingText = root.getAttribute('data-loading') || 'PDF wird geladen…';
        var errorText = root.getAttribute('data-error') || 'PDF konnte nicht angezeigt werden.';
        var downloadLabel = root.getAttribute('data-download-label') || 'Herunterladen';

        if (!url) {
            root.innerHTML = '<div class="pdf-embed-status pdf-embed-status--error" role="status">' +
                escapeHtml(errorText) + '</div>';
            return;
        }

        lockViewportForPdfZoom();
        root.classList.add('file-viewer-pdf-embed', 'pdf-embed--mobile');

        root.innerHTML =
            '<div class="pdf-embed-status" role="status">' + escapeHtml(loadingText) + '</div>' +
            '<div class="pdf-embed-zoom">' +
            '  <div class="pdf-embed-pages" hidden></div>' +
            '</div>';

        var pagesEl = root.querySelector('.pdf-embed-pages');
        var zoomEl = root.querySelector('.pdf-embed-zoom');
        var rendered = Object.create(null);
        var pdfDoc = null;
        var renderToken = 0;

        function computePageScale(page) {
            var isDesktop = (global.innerWidth || 0) >= 768;
            var padX = 32;
            var padY = 32;
            var maxW = isDesktop ? 900 : 1040;
            var availW = Math.floor((root.clientWidth || root.offsetWidth || 320) - padX);
            var cssW = Math.min(maxW, Math.max(120, availW));
            var baseViewport = page.getViewport({ scale: 1 });
            var pageScale = cssW / baseViewport.width;

            if (isDesktop && pdfDoc && pdfDoc.numPages === 1) {
                var rootH = root.clientHeight || root.offsetHeight || 0;
                if (rootH > 240) {
                    var fitH = (rootH - padY) / baseViewport.height;
                    pageScale = Math.min(pageScale, fitH);
                }
            }
            return Math.max(0.25, pageScale);
        }

        function renderPage(pageNum) {
            if (!pdfDoc || rendered[pageNum]) {
                return Promise.resolve();
            }
            var pageEl = pagesEl.querySelector('.pdf-embed-page[data-page="' + pageNum + '"]');
            if (!pageEl) {
                return Promise.resolve();
            }
            rendered[pageNum] = true;
            var token = renderToken;

            return pdfDoc.getPage(pageNum).then(function (page) {
                if (token !== renderToken) return;

                var canvas = pageEl.querySelector('canvas');
                var context = canvas.getContext('2d', { alpha: false });
                var pageScale = computePageScale(page);
                var outputScale = Math.min(Math.max(window.devicePixelRatio || 1, 2), 3);
                var viewport = page.getViewport({ scale: pageScale });
                var MAX_CANVAS_PIXELS = 16777216; // Safari iOS/iPadOS canvas area limit
                var pxW = Math.floor(viewport.width * outputScale);
                var pxH = Math.floor(viewport.height * outputScale);
                if (pxW * pxH > MAX_CANVAS_PIXELS) {
                    outputScale = Math.max(1, outputScale * Math.sqrt(MAX_CANVAS_PIXELS / (pxW * pxH)));
                }

                canvas.width = Math.max(1, Math.floor(viewport.width * outputScale));
                canvas.height = Math.max(1, Math.floor(viewport.height * outputScale));
                canvas.style.width = '100%';
                canvas.style.height = 'auto';
                pageEl.style.width = Math.floor(viewport.width) + 'px';

                var transform = outputScale !== 1
                    ? [outputScale, 0, 0, outputScale, 0, 0]
                    : null;

                return page.render({
                    canvasContext: context,
                    viewport: viewport,
                    transform: transform
                }).promise.then(function () {
                    root.classList.toggle('pdf-embed--scrollable', root.scrollHeight > root.clientHeight + 2);
                });
            }).catch(function () {
                rendered[pageNum] = false;
            });
        }

        function observePages() {
            if (!('IntersectionObserver' in window)) {
                var chain = Promise.resolve();
                for (var i = 1; i <= pdfDoc.numPages; i++) {
                    (function (n) {
                        chain = chain.then(function () { return renderPage(n); });
                    })(i);
                }
                return;
            }

            var observer = new IntersectionObserver(function (entries) {
                entries.forEach(function (entry) {
                    if (!entry.isIntersecting) return;
                    var n = parseInt(entry.target.getAttribute('data-page'), 10);
                    if (n) renderPage(n);
                });
            }, {
                root: root,
                rootMargin: '320px 0px',
                threshold: 0.01
            });

            Array.prototype.forEach.call(pagesEl.children, function (el) {
                observer.observe(el);
            });
            root._pdfEmbedObserver = observer;
        }

        function rebuildPages() {
            renderToken += 1;
            rendered = Object.create(null);
            if (root._pdfEmbedObserver) {
                root._pdfEmbedObserver.disconnect();
                root._pdfEmbedObserver = null;
            }
            pagesEl.innerHTML = '';
            for (var i = 1; i <= pdfDoc.numPages; i++) {
                pagesEl.appendChild(pagePlaceholder(i));
            }
            var seed = Math.min(2, pdfDoc.numPages);
            var chain = Promise.resolve();
            for (var p = 1; p <= seed; p++) {
                (function (n) {
                    chain = chain.then(function () { return renderPage(n); });
                })(p);
            }
            chain.then(observePages);
        }

        var resizeTimer = null;
        var lastRootW = root.clientWidth || 0;
        var lastRootH = root.clientHeight || 0;
        function onResize() {
            if (!pdfDoc) return;
            lastRootW = root.clientWidth || 0;
            lastRootH = root.clientHeight || 0;
            clearTimeout(resizeTimer);
            resizeTimer = setTimeout(rebuildPages, 180);
        }

        var resizeObserver = null;
        if ('ResizeObserver' in window) {
            resizeObserver = new ResizeObserver(function () {
                if (!pdfDoc) return;
                var w = root.clientWidth || 0;
                var h = root.clientHeight || 0;
                if (w > 0 && (Math.abs(w - lastRootW) > 2 || Math.abs(h - lastRootH) > 2)) {
                    onResize();
                }
            });
            resizeObserver.observe(root);
        }

        var mountToken = (root._pdfEmbedMountToken || 0) + 1;
        root._pdfEmbedMountToken = mountToken;
        root._pdfEmbedCleanup = function () {
            clearTimeout(resizeTimer);
            window.removeEventListener('resize', onResize);
            window.removeEventListener('orientationchange', onResize);
            if (resizeObserver) {
                resizeObserver.disconnect();
                resizeObserver = null;
            }
            if (root._pdfEmbedObserver) {
                root._pdfEmbedObserver.disconnect();
                root._pdfEmbedObserver = null;
            }
            if (pdfDoc && typeof pdfDoc.destroy === 'function') {
                try { pdfDoc.destroy(); } catch (_) {}
            }
            pdfDoc = null;
        };

        loadPdfJs()
            .then(function (pdfjsLib) {
                if (root._pdfEmbedMountToken !== mountToken) return null;
                return loadPdfDocument(pdfjsLib, url);
            })
            .then(function (pdf) {
                if (!pdf || root._pdfEmbedMountToken !== mountToken) {
                    if (pdf && typeof pdf.destroy === 'function') {
                        try { pdf.destroy(); } catch (_) {}
                    }
                    return;
                }
                pdfDoc = pdf;
                setStatus(root, '', false);
                pagesEl.hidden = false;
                rebuildPages();
                enableContainedZoom(root, zoomEl);

                if (root.getAttribute('data-pdf-zoom-controls') !== 'false') {
                    var bar = document.createElement('div');
                    bar.className = 'pdf-embed-zoom-bar';
                    bar.innerHTML =
                        '<button type="button" class="pdf-embed-zoom-btn" data-pdf-zoom="out" aria-label="Zoom out"><i class="bi bi-dash-lg" aria-hidden="true"></i></button>' +
                        '<button type="button" class="pdf-embed-zoom-btn pdf-embed-zoom-btn--reset" data-pdf-zoom="reset">100%</button>' +
                        '<button type="button" class="pdf-embed-zoom-btn" data-pdf-zoom="in" aria-label="Zoom in"><i class="bi bi-plus-lg" aria-hidden="true"></i></button>';
                    bar.addEventListener('pointerdown', function (ev) { ev.stopPropagation(); });
                    bar.addEventListener('click', function (ev) {
                        ev.stopPropagation();
                        var btn = ev.target && ev.target.closest ? ev.target.closest('[data-pdf-zoom]') : null;
                        if (!btn || !root._pdfEmbedZoomCtrl) return;
                        var act = btn.getAttribute('data-pdf-zoom');
                        if (act === 'in') root._pdfEmbedZoomCtrl.zoomIn();
                        else if (act === 'out') root._pdfEmbedZoomCtrl.zoomOut();
                        else if (act === 'reset') root._pdfEmbedZoomCtrl.reset();
                    });
                    var resetLabelBtn = bar.querySelector('[data-pdf-zoom="reset"]');
                    root.addEventListener('pdfembed:zoom', function (ev) {
                        if (resetLabelBtn && ev.detail) {
                            resetLabelBtn.textContent = Math.round((ev.detail.scale || 1) * 100) + '%';
                        }
                    });
                    root.appendChild(bar);
                }

                window.addEventListener('resize', onResize, { passive: true });
                window.addEventListener('orientationchange', onResize, { passive: true });
            })
            .catch(function (err) {
                if (root._pdfEmbedMountToken !== mountToken) return;
                if (global.console && typeof global.console.error === 'function') {
                    global.console.error('[PortalPdfEmbed] Failed to render PDF:', err);
                }
                setStatus(
                    root,
                    '<p class="mb-3">' + escapeHtml(errorText) + '</p>' +
                    '<a class="btn btn-outline-primary mod-pill-btn" href="' + escapeHtml(downloadUrl) + '" download data-pdf-download="1">' +
                    '<i class="bi bi-download"></i> ' + escapeHtml(downloadLabel) +
                    '</a>',
                    true
                );
            });
    }

    function unmount(root) {
        if (!root) return;
        root._pdfEmbedMountToken = (root._pdfEmbedMountToken || 0) + 1;
        if (typeof root._pdfEmbedCleanup === 'function') {
            root._pdfEmbedCleanup();
            root._pdfEmbedCleanup = null;
        }
        root._pdfEmbedZoomCtrl = null;
        if (root._pdfEmbedObserver) {
            root._pdfEmbedObserver.disconnect();
            root._pdfEmbedObserver = null;
        }
        root.innerHTML = '';
        delete root.dataset.pdfEmbedReady;
        root.classList.remove(
            'file-viewer-pdf-embed',
            'pdf-embed--mobile',
            'file-viewer-pdf-native',
            'pdf-embed--zoomed',
            'pdf-embed--scrollable',
            'pdf-embed--grabbing'
        );
        delete root.dataset.pdfEmbedJustDragged;
        restoreViewportAfterPdfZoom();
    }

    function mount(root) {
        if (!root || root.dataset.pdfEmbedReady === '1') {
            return;
        }
        root.dataset.pdfEmbedReady = '1';

        if (isDesktopNativePdf()) {
            mountNativeIframe(root);
            return;
        }
        mountPdfJs(root);
    }

    function mountThumb(root) {
        if (!root || root.dataset.pdfThumbReady === '1') {
            return;
        }
        var url = root.getAttribute('data-pdf-thumb-url');
        if (!url) return;
        root.dataset.pdfThumbReady = '1';

        if (isDesktopNativePdf()) {
            root.innerHTML =
                '<iframe src="' + escapeHtml(url) + '#toolbar=0&navpanes=0&scrollbar=0&page=1" ' +
                'title="PDF Vorschau" loading="lazy"></iframe>';
            return;
        }

        root.innerHTML =
            '<div class="pdf-mini-preview__placeholder">' +
            '  <i class="bi bi-file-earmark-pdf text-danger"></i>' +
            '</div>';

        var pdfDoc = null;
        loadPdfJs()
            .then(function (pdfjsLib) {
                return loadPdfDocument(pdfjsLib, url);
            })
            .then(function (pdf) {
                pdfDoc = pdf;
                return pdf.getPage(1);
            })
            .then(function (page) {
                var cssWidth = Math.max(160, Math.floor(root.clientWidth || root.offsetWidth || 260));
                var baseViewport = page.getViewport({ scale: 1 });
                var pageScale = cssWidth / baseViewport.width;
                var outputScale = Math.min(window.devicePixelRatio || 1, 2);
                var viewport = page.getViewport({ scale: pageScale });

                var canvas = document.createElement('canvas');
                canvas.className = 'pdf-thumb-canvas';
                canvas.width = Math.max(1, Math.floor(viewport.width * outputScale));
                canvas.height = Math.max(1, Math.floor(viewport.height * outputScale));
                canvas.style.width = '100%';
                canvas.style.height = 'auto';

                var context = canvas.getContext('2d', { alpha: false });
                var transform = outputScale !== 1
                    ? [outputScale, 0, 0, outputScale, 0, 0]
                    : null;

                return page.render({
                    canvasContext: context,
                    viewport: viewport,
                    transform: transform
                }).promise.then(function () {
                    root.innerHTML = '';
                    root.appendChild(canvas);
                });
            })
            .catch(function () {
                // Keep placeholder icon on error
            })
            .finally(function () {
                if (pdfDoc && typeof pdfDoc.destroy === 'function') {
                    try { pdfDoc.destroy(); } catch (_) {}
                }
            });
    }

    function autoMountThumbs(selector) {
        var nodes = document.querySelectorAll(selector || '[data-pdf-thumb-url]');
        if (!nodes.length) return;
        if (!('IntersectionObserver' in window)) {
            Array.prototype.forEach.call(nodes, mountThumb);
            return;
        }
        var observer = new IntersectionObserver(function (entries, obs) {
            entries.forEach(function (entry) {
                if (!entry.isIntersecting) return;
                mountThumb(entry.target);
                obs.unobserve(entry.target);
            });
        }, { rootMargin: '120px 0px' });

        Array.prototype.forEach.call(nodes, function (el) {
            if (el.dataset.pdfThumbReady !== '1' && el.dataset.pdfThumbObserved !== '1') {
                el.dataset.pdfThumbObserved = '1';
                observer.observe(el);
            }
        });
    }

    function autoMount(selector) {
        var nodes = document.querySelectorAll(selector || '[data-pdf-embed]');
        Array.prototype.forEach.call(nodes, mount);
    }

    function zoomIn(root) {
        if (root && root._pdfEmbedZoomCtrl) root._pdfEmbedZoomCtrl.zoomIn();
    }

    function zoomOut(root) {
        if (root && root._pdfEmbedZoomCtrl) root._pdfEmbedZoomCtrl.zoomOut();
    }

    function resetZoom(root) {
        if (root && root._pdfEmbedZoomCtrl) root._pdfEmbedZoomCtrl.reset();
    }

    function getZoom(root) {
        return (root && root._pdfEmbedZoomCtrl) ? root._pdfEmbedZoomCtrl.getScale() : 1;
    }

    global.PortalPdfEmbed = {
        mount: mount,
        unmount: unmount,
        autoMount: autoMount,
        mountThumb: mountThumb,
        autoMountThumbs: autoMountThumbs,
        isDesktopNativePdf: isDesktopNativePdf,
        zoomIn: zoomIn,
        zoomOut: zoomOut,
        resetZoom: resetZoom,
        getZoom: getZoom
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', function () {
            autoMount();
            autoMountThumbs();
        });
    } else {
        autoMount();
        autoMountThumbs();
    }
})(window);
