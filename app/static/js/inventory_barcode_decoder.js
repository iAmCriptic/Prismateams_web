/**
 * Gemeinsamer Barcode- & QR-Code-Decoder für Inventar-Scanner.
 * Kombiniert:
 * 1. Native BarcodeDetector API (Hardware-beschleunigt, ideal für 1D-Barcodes)
 * 2. jsQR (schnelle QR-Code-Erkennung)
 * 3. ZXing MultiFormatReader (1D/2D-Fallback mit ROI-Crop, GlobalHistogramBinarizer & 90°-Rotation)
 */
(function (global) {
    'use strict';

    const NATIVE_DESIRED_FORMATS = [
        'qr_code',
        'code_128',
        'code_39',
        'code_93',
        'ean_13',
        'ean_8',
        'upc_a',
        'upc_e',
        'itf',
        'codabar',
        'data_matrix',
        'aztec',
        'pdf417',
    ];

    const NATIVE_1D_FORMATS = new Set([
        'code_128',
        'code_39',
        'code_93',
        'ean_13',
        'ean_8',
        'upc_a',
        'upc_e',
        'itf',
        'codabar',
    ]);

    const ZXING_FORMAT_NAMES = [
        'QR_CODE',
        'CODE_128',
        'CODE_39',
        'CODE_93',
        'EAN_13',
        'EAN_8',
        'UPC_A',
        'UPC_E',
        'ITF',
        'CODABAR',
        'RSS_14',
        'RSS_EXPANDED',
        'DATA_MATRIX',
        'AZTEC',
        'PDF_417',
    ];

    class InventoryBarcodeDecoder {
        constructor() {
            this._nativeInitPromise = null;
            this._nativeDetector = null;
            this._nativeSupports1D = false;
            this._nativeBusy = false;

            this._zxingReader = null;
            this._roiCanvas = null;
            this._scaledCanvas = null;
            this._rotCanvas = null;
            this._frameCount = 0;
            this._zxingAttempt = 0;
        }

        async _ensureNativeDetector() {
            if (this._nativeInitPromise) return this._nativeInitPromise;
            this._nativeInitPromise = (async () => {
                if (typeof global.BarcodeDetector !== 'function') {
                    return null;
                }
                try {
                    let formats = NATIVE_DESIRED_FORMATS;
                    if (typeof global.BarcodeDetector.getSupportedFormats === 'function') {
                        const supported = await global.BarcodeDetector.getSupportedFormats();
                        if (Array.isArray(supported) && supported.length > 0) {
                            const supportedSet = new Set(supported);
                            formats = NATIVE_DESIRED_FORMATS.filter((f) => supportedSet.has(f));
                        }
                    }
                    if (!formats.length) return null;
                    this._nativeSupports1D = formats.some((f) => NATIVE_1D_FORMATS.has(f));
                    this._nativeDetector = new global.BarcodeDetector({ formats });
                    return this._nativeDetector;
                } catch (err) {
                    console.warn('BarcodeDetector Init fehlgeschlagen, nutze ZXing-Fallback:', err);
                    this._nativeDetector = null;
                    this._nativeSupports1D = false;
                    return null;
                }
            })();
            return this._nativeInitPromise;
        }

        async _detectNative(canvas) {
            const detector = await this._ensureNativeDetector();
            if (!detector || this._nativeBusy || !canvas || !canvas.width || !canvas.height) {
                return null;
            }
            this._nativeBusy = true;
            try {
                const results = await detector.detect(canvas);
                if (Array.isArray(results) && results.length > 0) {
                    for (const item of results) {
                        const raw = item && typeof item.rawValue === 'string' ? item.rawValue.trim() : '';
                        if (raw) return raw;
                    }
                }
                return null;
            } catch (_err) {
                return null;
            } finally {
                this._nativeBusy = false;
            }
        }

        _ensureZxingReader() {
            if (this._zxingReader) return this._zxingReader;
            const ZX = global.ZXing;
            if (!ZX || !ZX.MultiFormatReader || !ZX.HTMLCanvasElementLuminanceSource || !ZX.BinaryBitmap) {
                return null;
            }
            try {
                const reader = new ZX.MultiFormatReader();
                const hints = new Map();
                if (ZX.DecodeHintType && ZX.BarcodeFormat) {
                    const formats = [];
                    for (const name of ZXING_FORMAT_NAMES) {
                        if (ZX.BarcodeFormat[name] !== undefined) {
                            formats.push(ZX.BarcodeFormat[name]);
                        }
                    }
                    if (formats.length > 0) {
                        hints.set(ZX.DecodeHintType.POSSIBLE_FORMATS, formats);
                    }
                    hints.set(ZX.DecodeHintType.TRY_HARDER, true);
                }
                reader.setHints(hints);
                this._zxingReader = reader;
                return this._zxingReader;
            } catch (err) {
                console.warn('ZXing MultiFormatReader Init fehlgeschlagen:', err);
                return null;
            }
        }

        _decodeZxingSingleCanvas(canvas, useGlobalBinarizer) {
            const reader = this._ensureZxingReader();
            const ZX = global.ZXing;
            if (!reader || !ZX || !canvas || !canvas.width || !canvas.height) return null;

            const Binarizer = (useGlobalBinarizer && ZX.GlobalHistogramBinarizer)
                ? ZX.GlobalHistogramBinarizer
                : ZX.HybridBinarizer;
            if (!Binarizer) return null;

            try {
                const luminance = new ZX.HTMLCanvasElementLuminanceSource(canvas);
                // @zxing/library HTMLCanvasElementLuminanceSource.rotateCounterClockwise() mutiert Buffer ohne width/height-Update;
                // 90°-Drehung wird explizit über _rotCanvas abgedeckt.
                luminance.isRotateSupported = () => false;

                try {
                    const binary = new ZX.BinaryBitmap(new Binarizer(luminance));
                    const result = reader.decodeWithState(binary);
                    const text = result && result.getText ? result.getText() : null;
                    if (text) return text;
                } catch (_normalErr) {
                    // Normaler Versuch fehlgeschlagen → invertiert versuchen
                } finally {
                    if (typeof reader.reset === 'function') reader.reset();
                }

                if (typeof luminance.invert === 'function') {
                    try {
                        const invBinary = new ZX.BinaryBitmap(new Binarizer(luminance.invert()));
                        const invResult = reader.decodeWithState(invBinary);
                        const invText = invResult && invResult.getText ? invResult.getText() : null;
                        if (invText) return invText;
                    } catch (_invErr) {
                        // Kein Code gefunden
                    } finally {
                        if (typeof reader.reset === 'function') reader.reset();
                    }
                }
                return null;
            } catch (_err) {
                return null;
            }
        }

        _drawRoiCanvas(srcCanvas) {
            const w = srcCanvas.width;
            const h = srcCanvas.height;
            const cropW = Math.max(1, Math.round(w * 0.78));
            const cropH = Math.max(1, Math.round(h * 0.56));
            const sx = Math.floor((w - cropW) / 2);
            const sy = Math.floor((h - cropH) / 2);

            const maxDim = 960;
            const scale = cropW > maxDim ? (maxDim / cropW) : 1;
            const dstW = Math.max(1, Math.round(cropW * scale));
            const dstH = Math.max(1, Math.round(cropH * scale));

            if (!this._roiCanvas) this._roiCanvas = document.createElement('canvas');
            const roi = this._roiCanvas;
            if (roi.width !== dstW || roi.height !== dstH) {
                roi.width = dstW;
                roi.height = dstH;
            }
            const ctx = roi.getContext('2d', { willReadFrequently: true });
            if (!ctx) return null;
            ctx.drawImage(srcCanvas, sx, sy, cropW, cropH, 0, 0, dstW, dstH);
            return roi;
        }

        _drawScaledCanvas(srcCanvas, maxDim = 960) {
            const w = srcCanvas.width;
            const h = srcCanvas.height;
            if (w <= maxDim && h <= maxDim) return srcCanvas;
            const scale = Math.min(maxDim / w, maxDim / h);
            const dstW = Math.max(1, Math.round(w * scale));
            const dstH = Math.max(1, Math.round(h * scale));
            if (!this._scaledCanvas) this._scaledCanvas = document.createElement('canvas');
            const dst = this._scaledCanvas;
            if (dst.width !== dstW || dst.height !== dstH) {
                dst.width = dstW;
                dst.height = dstH;
            }
            const ctx = dst.getContext('2d', { willReadFrequently: true });
            if (!ctx) return srcCanvas;
            ctx.drawImage(srcCanvas, 0, 0, dstW, dstH);
            return dst;
        }

        _drawRotated90(srcCanvas) {
            if (!srcCanvas || !srcCanvas.width || !srcCanvas.height) return null;
            if (!this._rotCanvas) this._rotCanvas = document.createElement('canvas');
            const rot = this._rotCanvas;
            if (rot.width !== srcCanvas.height || rot.height !== srcCanvas.width) {
                rot.width = srcCanvas.height;
                rot.height = srcCanvas.width;
            }
            const ctx = rot.getContext('2d', { willReadFrequently: true });
            if (!ctx) return null;
            ctx.save();
            ctx.translate(rot.width / 2, rot.height / 2);
            ctx.rotate(Math.PI / 2);
            ctx.drawImage(srcCanvas, -srcCanvas.width / 2, -srcCanvas.height / 2);
            ctx.restore();
            return rot;
        }

        decodeZxing(canvas) {
            if (!canvas || !canvas.width || !canvas.height) return null;
            const roi = this._drawRoiCanvas(canvas);
            if (roi) {
                // GlobalHistogramBinarizer ist für 1D-Barcodes deutlich robuster als HybridBinarizer
                const roiHit = this._decodeZxingSingleCanvas(roi, true);
                if (roiHit) return roiHit;

                // 90°-Drehung auf dem kompakten ROI-Canvas für hochkant gehaltene Barcodes
                const rotRoi = this._drawRotated90(roi);
                if (rotRoi) {
                    const rotHit = this._decodeZxingSingleCanvas(rotRoi, true);
                    if (rotHit) return rotHit;
                }
            }

            this._zxingAttempt = (this._zxingAttempt + 1) % 2;
            if (this._zxingAttempt === 0) {
                const scaled = this._drawScaledCanvas(canvas, 960);
                const fullHit = this._decodeZxingSingleCanvas(scaled, false);
                if (fullHit) return fullHit;
            }
            return null;
        }

        _decodeJsQR(canvas) {
            const jsQRFunction = global.jsQR;
            if (typeof jsQRFunction !== 'function' || !canvas || !canvas.width || !canvas.height) {
                return null;
            }
            const target = this._drawScaledCanvas(canvas, 960);
            const ctx = target.getContext('2d', { willReadFrequently: true });
            if (!ctx) return null;
            const imageData = ctx.getImageData(0, 0, target.width, target.height);
            const code = jsQRFunction(imageData.data, imageData.width, imageData.height, {
                inversionAttempts: 'attemptBoth',
            });
            return code && code.data ? code.data : null;
        }

        /**
         * Dekodiert einen Video-Frame auf Basis von QR-Code + 1D-Barcodes.
         * @param {HTMLCanvasElement} canvas
         * @returns {Promise<string|null>}
         */
        async decodeFrame(canvas) {
            if (!canvas || !canvas.width || !canvas.height) return null;
            this._frameCount += 1;

            // Native BarcodeDetector parallel anstoßen, während jsQR synchron läuft
            const nativePromise = this._detectNative(canvas);

            const qrText = this._decodeJsQR(canvas);
            if (qrText) return qrText;

            const nativeText = await nativePromise;
            if (nativeText) return nativeText;

            // ZXing-Fallback: ohne nativen 1D-Support jeden 2. Frame, sonst alle 6 Frames als Zusatznetz
            const zxingInterval = this._nativeSupports1D ? 6 : 2;
            if (this._frameCount % zxingInterval === 0) {
                const zxingText = this.decodeZxing(canvas);
                if (zxingText) return zxingText;
            }
            return null;
        }
    }

    global.InventoryBarcodeDecoder = InventoryBarcodeDecoder;
})(window);
