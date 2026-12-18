from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_apple_pdf_helper_assets_and_templates():
    helper_js = ROOT / "app" / "static" / "js" / "apple-pdf-helper.js"
    assert helper_js.is_file()
    js_text = helper_js.read_text(encoding="utf-8")
    assert "PortalApplePdf" in js_text
    assert "isApplePdfPlatform" in js_text
    assert "hookCanvasIframes" in js_text

    pdf_embed_js = (ROOT / "app" / "static" / "js" / "pdf-embed.js").read_text(encoding="utf-8")
    assert "isAppleMobileOrTablet" in pdf_embed_js
    assert "function isDesktopNativePdf()" in pdf_embed_js
    assert "return false;" in pdf_embed_js

    assert "data-pdf-view" in js_text
    assert "data-pdf-download" in js_text
    assert "if (!isApplePdfPlatform()) {\n        return;\n    }" not in js_text

    for rel in ("app/templates/base.html", "app/templates/canvas/edit.html"):
        tpl = (ROOT / rel).read_text(encoding="utf-8")
        assert "js/apple-pdf-helper.js" in tpl
        assert "PRISMATEAMS_PDF_I18N" in tpl

    kanban_board = (ROOT / "app" / "templates" / "kanban" / "board.html").read_text(encoding="utf-8")
    assert 'id="kanbanLightboxDownload"' in kanban_board
    assert 'id="kanbanLightboxDownload" href="#" target="_blank"' not in kanban_board
