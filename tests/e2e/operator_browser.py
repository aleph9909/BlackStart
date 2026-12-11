"""Browser acceptance for a running BlackStart workstation with real telemetry."""

import argparse
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def verify(url: str, output: Path, executable: Path | None = None) -> None:
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=executable,
            args=["--disable-dev-shm-usage"],
        )
        page = browser.new_page(viewport={"width": 1450, "height": 1070})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        expect(page.get_by_role("heading", name="Plant Overview")).to_be_visible()
        expect(page.locator(".statusbar").get_by_text("Live", exact=True)).to_be_visible(
            timeout=35000
        )
        expect(page.locator(".metric-value").first).to_have_text(re.compile(r"\d+\.\d+ °C"))
        page.get_by_role("button", name="P-101 · Circulation pump").click()
        expect(page.get_by_role("heading", name="P-101 · Circulation pump")).to_be_visible()
        # Capture running circulation rather than the scheduled stop/trip transition.
        expect(page.locator(".statusbar").get_by_text("RUNNING", exact=True)).to_be_visible(
            timeout=60000
        )
        page.screenshot(path=output / "plant-overview.jpg", quality=84, animations="disabled")

        page.get_by_role("link", name="Controls & Safety").click()
        expect(page.get_by_role("heading", name="Accepted intent")).to_be_visible()
        expect(page.get_by_role("rowheader", name="PID process variable")).to_be_visible()
        page.get_by_role("link", name="Process Historian").click()
        expect(
            page.get_by_text("Last observation per wall-time bucket", exact=False)
        ).to_be_visible()
        expect(page.get_by_role("img", name="Trend in °C, observed UTC")).to_be_visible(
            timeout=30000
        )

        page.get_by_role("link", name="Fault Laboratory").click()
        page.get_by_role("button", name="Run scenario").click()
        expect(page.locator(".run-status").get_by_text("PASS", exact=True)).to_be_visible(
            timeout=30000
        )
        with page.expect_download() as report:
            page.get_by_role("link", name="report.md").click()
        assert report.value.suggested_filename == "report.md"
        page.get_by_text("Equipment and alarm transitions").click()
        expect(page.get_by_role("cell", name="FAULTED", exact=True).first).to_be_visible()
        page.screenshot(
            path=output / "fault-laboratory.jpg", quality=84, animations="disabled", full_page=True
        )

        page.get_by_role("link", name="Digital Twin").click()
        page.get_by_label("Intervention", exact=True).select_option("resistance_factor")
        page.get_by_role("button", name="Compare trajectories").click()
        expect(
            page.locator(".notice.cyan").filter(has_text="SIMULATED COUNTERFACTUAL")
        ).to_be_visible(timeout=30000)
        page.get_by_label("Trace", exact=True).select_option("flow_kg_s")
        expect(page.get_by_role("img", name="Trend in kg/s, simulation seconds")).to_be_visible()
        page.screenshot(
            path=output / "digital-twin.jpg", quality=84, animations="disabled", full_page=True
        )

        page.get_by_role("link", name="AI Investigator").click()
        expect(page.get_by_role("heading", name="Engineering investigation")).to_be_visible()
        status = page.request.get(f"{url}/api/config").json()
        if not status["ai_available"]:
            expect(page.get_by_role("button", name="Investigate", exact=True)).to_be_disabled()
        page.get_by_role("link", name="Operations & Approvals").click()
        expect(page.get_by_text("Browser access is read-only", exact=False)).to_be_visible()
        page.get_by_role("link", name="System Health").click()
        expect(page.get_by_role("heading", name="Historian and MQTT pipeline")).to_be_visible()
        expect(page.get_by_text("mqtt up", exact=True)).to_be_visible(timeout=20000)

        page.set_viewport_size({"width": 390, "height": 844})
        page.get_by_role("link", name="Plant Overview").click()
        expect(page.get_by_role("heading", name="Plant Overview")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--screenshots", type=Path, default=Path("artifacts/operator-browser"))
    parser.add_argument("--executable", type=Path)
    args = parser.parse_args()
    verify(args.url, args.screenshots, args.executable)
