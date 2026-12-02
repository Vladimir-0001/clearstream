from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"


def test_app_shell_does_not_zoom() -> None:
    # The iPhone app is a WebView around this page; pinch, double-tap or focus zoom
    # leaves it magnified and cut off at the edges.
    page = (STATIC / "index.html").read_text()
    assert "maximum-scale=1" in page and "user-scalable=no" in page
    assert "touch-action: manipulation" in (STATIC / "base.css").read_text()
    # iOS ignores user-scalable=no in Home Screen apps; the app refuses pinch itself.
    assert '"gesturestart", (e) => e.preventDefault()' in (STATIC / "app.js").read_text()
