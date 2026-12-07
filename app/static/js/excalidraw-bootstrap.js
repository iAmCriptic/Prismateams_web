/**
 * ESM bootstrap for Excalidraw 0.18.1 (local vendor assets only, no external CDNs).
 */
const BOOT = window.EXCALIDRAW_BOOTSTRAP || {};

const REACT_URLS = [
    BOOT.reactUrl || '/static/vendor/excalidraw/deps/react.js',
    BOOT.reactFallbackUrl,
].filter(Boolean);

const REACT_DOM_URLS = [
    BOOT.reactDomUrl || '/static/vendor/excalidraw/deps/react-dom.js',
    BOOT.reactDomFallbackUrl,
].filter(Boolean);

const EXCALIDRAW_URLS = [
    BOOT.moduleUrl || '/static/vendor/excalidraw/prod/index.js',
    BOOT.moduleFallback,
].filter(Boolean);

const COLLAB_URL = BOOT.collabUrl;
const EDITOR_URL = BOOT.editorUrl;

async function loadClassicScript(src) {
    await new Promise((resolve, reject) => {
        const script = document.createElement('script');
        script.src = src;
        script.onload = resolve;
        script.onerror = () => reject(new Error(`Failed to load ${src}`));
        document.head.appendChild(script);
    });
}

async function importWithFallback(urls, name) {
    let lastError = null;
    for (const url of urls) {
        if (!url) continue;
        try {
            const mod = await import(/* webpackIgnore: true */ url);
            if (mod) return mod;
        } catch (err) {
            lastError = err;
            console.warn(`[Excalidraw] Failed to load ${name} from ${url}:`, err);
        }
    }
    throw lastError || new Error(`Failed to load ${name} from all candidate URLs`);
}

async function start() {
    const [ReactModule, ReactDOMModule] = await Promise.all([
        importWithFallback(REACT_URLS, 'React'),
        importWithFallback(REACT_DOM_URLS, 'ReactDOM'),
    ]);

    let ExcalidrawLib = null;
    try {
        ExcalidrawLib = await importWithFallback(EXCALIDRAW_URLS, 'Excalidraw module');
    } catch (err) {
        if (BOOT.assetFallback) {
            window.EXCALIDRAW_ASSET_PATH = BOOT.assetFallback;
        }
        throw err;
    }

    window.React = ReactModule.default || ReactModule;
    window.ReactDOM = ReactDOMModule.default || ReactDOMModule;
    window.ExcalidrawLib = ExcalidrawLib;

    if (COLLAB_URL) {
        await loadClassicScript(COLLAB_URL);
    }
    if (EDITOR_URL) {
        await loadClassicScript(EDITOR_URL);
    }
    if (typeof window.excalidrawEditorBoot === 'function') {
        window.excalidrawEditorBoot();
    }
}

start().catch((err) => {
    console.error('Excalidraw bootstrap failed:', err);
    const root = document.getElementById('excalidraw-root');
    if (root) {
        root.innerHTML = '<div class="alert alert-danger m-3 p-4">Excalidraw Editor konnte nicht geladen werden. Bitte prüfen Sie die Konsolen-Logs oder laden Sie die Seite neu.</div>';
    }
});
