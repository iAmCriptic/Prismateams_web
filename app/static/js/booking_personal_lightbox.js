(function () {
    'use strict';

    function initBpMediaLightbox() {
        const lbRoot = document.getElementById('bpMediaLightbox');
        if (!lbRoot || lbRoot.dataset.bpLbInit === '1') return;
        lbRoot.dataset.bpLbInit = '1';

        const lbStage = document.getElementById('bpLightboxStage');
        const lbImg = document.getElementById('bpLightboxImg');
        const lbPdf = document.getElementById('bpLightboxPdf');
        const lbFallback = document.getElementById('bpLightboxFallback');
        const lbFallbackName = document.getElementById('bpLightboxFallbackName');
        const lbFallbackDownload = document.getElementById('bpLightboxFallbackDownload');
        const lbZoomControls = document.getElementById('bpLightboxZoomControls');
        const lbTitle = document.getElementById('bpLightboxTitle');
        const lbOpenTab = document.getElementById('bpLightboxOpenTab');
        const lbDownload = document.getElementById('bpLightboxDownload');
        const lbCloseBtn = document.getElementById('bpLightboxClose');
        const lbZoomInBtn = document.getElementById('bpLightboxZoomIn');
        const lbZoomOutBtn = document.getElementById('bpLightboxZoomOut');
        const lbZoomResetBtn = document.getElementById('bpLightboxZoomReset');
        const lbPrevBtn = document.getElementById('bpLightboxPrev');
        const lbNextBtn = document.getElementById('bpLightboxNext');

        const IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'webp', 'gif', 'svg', 'bmp', 'avif']);
        let lbItems = [];
        let lbIndex = 0;
        let lbScale = 1;
        let lbPanX = 0;
        let lbPanY = 0;
        let lbDragging = false;
        let lbDragMoved = false;
        let lbStartX = 0;
        let lbStartY = 0;

        function isPdfActive() {
            return Boolean(lbPdf && !lbPdf.hidden);
        }

        function applyTransform() {
            if (!lbImg) return;
            lbImg.style.transform = `translate3d(${lbPanX}px, ${lbPanY}px, 0) scale(${lbScale})`;
            lbImg.classList.toggle('is-zoomed', lbScale > 1.01);
            if (lbZoomResetBtn && !isPdfActive()) {
                lbZoomResetBtn.textContent = `${Math.round(lbScale * 100)}%`;
            }
        }

        function resetZoom() {
            lbScale = 1;
            lbPanX = 0;
            lbPanY = 0;
            if (isPdfActive() && window.PortalPdfEmbed && typeof window.PortalPdfEmbed.resetZoom === 'function') {
                window.PortalPdfEmbed.resetZoom(lbPdf);
            }
            applyTransform();
        }

        function setZoom(nextScale) {
            if (isPdfActive() && window.PortalPdfEmbed) {
                const cur = typeof window.PortalPdfEmbed.getZoom === 'function' ? window.PortalPdfEmbed.getZoom(lbPdf) : 1;
                if (nextScale > cur && typeof window.PortalPdfEmbed.zoomIn === 'function') {
                    window.PortalPdfEmbed.zoomIn(lbPdf);
                } else if (nextScale < cur && typeof window.PortalPdfEmbed.zoomOut === 'function') {
                    window.PortalPdfEmbed.zoomOut(lbPdf);
                }
                return;
            }
            lbScale = Math.min(4, Math.max(0.5, Number(nextScale) || 1));
            if (lbScale <= 1.01) {
                lbPanX = 0;
                lbPanY = 0;
            }
            applyTransform();
        }

        function unmountPdf() {
            if (!lbPdf) return;
            if (window.PortalPdfEmbed && typeof window.PortalPdfEmbed.unmount === 'function') {
                window.PortalPdfEmbed.unmount(lbPdf);
            } else {
                lbPdf.innerHTML = '';
            }
            lbPdf.hidden = true;
            lbPdf.removeAttribute('data-pdf-url');
            lbPdf.removeAttribute('data-download-url');
        }

        function renderSlide() {
            const item = lbItems[lbIndex];
            if (!item) return;
            const ext = (item.ext || '').toLowerCase();
            const isPdf = ext === 'pdf';
            const isImg = IMAGE_EXTS.has(ext) || item.kind === 'image';

            resetZoom();
            if (lbZoomResetBtn) lbZoomResetBtn.textContent = '100%';
            unmountPdf();
            if (lbImg) { lbImg.hidden = true; lbImg.src = ''; }
            if (lbFallback) lbFallback.hidden = true;

            if (isPdf && lbPdf) {
                if (lbZoomControls) lbZoomControls.hidden = false;
                lbPdf.hidden = false;
                lbPdf.setAttribute('data-pdf-url', item.src);
                lbPdf.setAttribute('data-download-url', item.src);
                lbPdf.setAttribute('aria-label', item.title || 'PDF');
                if (window.PortalPdfEmbed && typeof window.PortalPdfEmbed.mount === 'function') {
                    window.PortalPdfEmbed.mount(lbPdf);
                } else {
                    const frame = document.createElement('iframe');
                    frame.className = 'file-viewer-pdf-frame';
                    frame.src = item.src;
                    frame.title = item.title || 'PDF';
                    lbPdf.appendChild(frame);
                }
            } else if (isImg && lbImg) {
                if (lbZoomControls) lbZoomControls.hidden = false;
                lbImg.hidden = false;
                lbImg.src = item.src;
                lbImg.alt = item.title || '';
            } else if (lbFallback) {
                if (lbZoomControls) lbZoomControls.hidden = true;
                lbFallback.hidden = false;
                if (lbFallbackName) lbFallbackName.textContent = item.title || '';
                if (lbFallbackDownload) {
                    lbFallbackDownload.href = item.src;
                    lbFallbackDownload.setAttribute('download', item.title || '');
                }
            }

            if (lbTitle) lbTitle.textContent = item.title || '';
            if (lbOpenTab) {
                lbOpenTab.href = item.src || '#';
                lbOpenTab.hidden = !item.src;
            }
            if (lbDownload) {
                lbDownload.href = item.src || '#';
                lbDownload.hidden = !item.src;
                lbDownload.setAttribute('download', item.title || '');
            }

            const hasMultiple = lbItems.length > 1;
            if (lbPrevBtn) lbPrevBtn.hidden = !hasMultiple;
            if (lbNextBtn) lbNextBtn.hidden = !hasMultiple;
        }

        function closeLightbox() {
            unmountPdf();
            lbRoot.hidden = true;
            if (lbImg) lbImg.src = '';
            document.body.style.overflow = '';
        }

        function step(delta) {
            if (lbItems.length <= 1) return;
            lbIndex = (lbIndex + delta + lbItems.length) % lbItems.length;
            renderSlide();
        }

        window.openBpMediaPreview = function (items, startIndex) {
            if (!Array.isArray(items) || !items.length) return;
            lbItems = items;
            lbIndex = Math.max(0, Math.min(items.length - 1, Number(startIndex) || 0));
            lbRoot.hidden = false;
            document.body.style.overflow = 'hidden';
            renderSlide();
        };

        window.openBpFieldPreview = function (triggerEl) {
            const itemEl = triggerEl.closest('.bp-detail-file-item');
            const listEl = triggerEl.closest('.bp-detail-file-list');
            if (!itemEl || !listEl) return;
            const allEls = Array.from(listEl.querySelectorAll('.bp-detail-file-item[data-bp-preview-src]'));
            const items = allEls.map(el => ({
                src: el.dataset.bpPreviewSrc,
                title: el.dataset.bpPreviewName || 'Datei',
                ext: el.dataset.bpPreviewExt || ''
            }));
            const idx = Math.max(0, allEls.indexOf(itemEl));
            window.openBpMediaPreview(items, idx);
        };

        window.openBpThumbPreview = function (linkEl) {
            const wrap = linkEl.closest('.bp-thumbnails');
            if (!wrap) return;
            const allLinks = Array.from(wrap.querySelectorAll('.bp-thumb-preview-link[data-bp-preview-src]'));
            const items = allLinks.map(el => ({
                src: el.dataset.bpPreviewSrc,
                title: el.dataset.bpPreviewName || 'Bild',
                ext: el.dataset.bpPreviewExt || 'png',
                kind: 'image'
            }));
            const idx = Math.max(0, allLinks.indexOf(linkEl));
            window.openBpMediaPreview(items, idx);
        };

        if (lbCloseBtn) lbCloseBtn.addEventListener('click', closeLightbox);
        if (lbPrevBtn) lbPrevBtn.addEventListener('click', () => step(-1));
        if (lbNextBtn) lbNextBtn.addEventListener('click', () => step(1));
        if (lbZoomInBtn) lbZoomInBtn.addEventListener('click', () => {
            if (isPdfActive() && window.PortalPdfEmbed && window.PortalPdfEmbed.zoomIn) {
                window.PortalPdfEmbed.zoomIn(lbPdf);
                return;
            }
            setZoom(lbScale + 0.35);
        });
        if (lbZoomOutBtn) lbZoomOutBtn.addEventListener('click', () => {
            if (isPdfActive() && window.PortalPdfEmbed && window.PortalPdfEmbed.zoomOut) {
                window.PortalPdfEmbed.zoomOut(lbPdf);
                return;
            }
            setZoom(lbScale - 0.35);
        });
        if (lbZoomResetBtn) lbZoomResetBtn.addEventListener('click', resetZoom);

        if (lbImg) {
            lbImg.addEventListener('click', function () {
                if (lbDragMoved) { lbDragMoved = false; return; }
                if (lbScale > 1.05) resetZoom();
                else setZoom(2);
            });
            lbImg.addEventListener('mousedown', function (e) {
                if (lbScale <= 1.01) return;
                lbDragging = true;
                lbDragMoved = false;
                lbStartX = e.clientX - lbPanX;
                lbStartY = e.clientY - lbPanY;
                lbImg.classList.add('is-dragging');
                e.preventDefault();
            });
            window.addEventListener('mousemove', function (e) {
                if (!lbDragging) return;
                lbDragMoved = true;
                lbPanX = e.clientX - lbStartX;
                lbPanY = e.clientY - lbStartY;
                applyTransform();
            });
            window.addEventListener('mouseup', function () {
                if (!lbDragging) return;
                lbDragging = false;
                lbImg.classList.remove('is-dragging');
            });
        }

        if (lbStage) {
            lbStage.addEventListener('click', function (e) {
                if (e.target === lbStage) closeLightbox();
            });
        }

        document.addEventListener('keydown', function (e) {
            if (lbRoot.hidden) return;
            if (e.key === 'Escape') closeLightbox();
            else if (e.key === 'ArrowLeft') step(-1);
            else if (e.key === 'ArrowRight') step(1);
        });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initBpMediaLightbox);
    } else {
        initBpMediaLightbox();
    }
})();
