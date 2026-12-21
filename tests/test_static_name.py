"""Public names may change independently of the IDs that keep upgrades and sessions working."""
import json
from pathlib import Path
from xml.etree import ElementTree

from app.security import display_client

ROOT = Path(__file__).resolve().parents[1]


def test_installed_names_and_ids() -> None:
    web = json.loads((ROOT / "app/static/manifest.webmanifest").read_text())
    assert (web["name"], web["short_name"], web["id"]) == ("Static", "Static", "/")
    expo = json.loads((ROOT / "mobile/app.json").read_text())["expo"]
    assert (expo["name"], expo["ios"]["bundleIdentifier"]) == ("Static", "net.clearstream.app")
    assert expo["android"]["package"] == "local.clearview.mobile"
    android = ROOT / "apps/android/app/src/main"
    strings = ElementTree.parse(android / "res/values/strings.xml")  # noqa: S314
    assert strings.findtext("string[@name='app_name']") == "Static"
    assert 'applicationId = "com.clearstream.android"' in (android.parents[1] / "build.gradle.kts").read_text()
    desktop = json.loads((ROOT / "apps/desktop/package.json").read_text())
    assert desktop["description"] == "Static"
    assert desktop["productName"] == desktop["build"]["productName"] == "Clearstream"
    assert desktop["build"]["appId"] == "app.clearstream.desktop"


def test_tv_launchers_keep_their_package_identity() -> None:
    launcher = ROOT / "apps/tv-web/launcher"
    webos = json.loads((launcher / "appinfo.json").read_text())
    assert (webos["title"], webos["id"]) == ("Static", "com.clearstream.tv")
    widget = ElementTree.parse(launcher / "config.xml").getroot()  # noqa: S314
    assert widget.findtext("{*}name") == "Static"
    assert "Static" in widget.findtext("{*}description", "")
    assert widget.get("id") == "http://clearstream.app/tv"
    app = widget.find("{*}application")
    assert app is not None and (app.get("id"), app.get("package")) == ("ClrStrmTV0.Clearstream", "ClrStrmTV0")
    assert "title=Static" in (ROOT / "apps/roku/manifest").read_text().splitlines()


def test_existing_sign_in_labels_change_only_for_known_clients() -> None:
    assert display_client("Clearstream app on iPhone") == "Static app on iPhone"
    assert display_client("Clearstream TV (android)") == "Android TV"
    assert display_client("Clearstream TV (browser)") == "TV"
    assert display_client("Clearstream House") == "Clearstream House"
