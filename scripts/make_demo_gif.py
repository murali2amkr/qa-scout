"""Record docs/demo.gif from a real `qa-scout permissions --no-llm` run on the demo shop.

pip install pillow && python scripts/make_demo_gif.py
"""

from __future__ import annotations

import html
import io
import os
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from eval.verify_generated_tests import DEMO_CREDS, start_shop  # noqa: E402

W, H = 1000, 600


def terminal_html(lines: list[str]) -> str:
    body = html.escape("\n".join(lines))
    return (
        f"<body style='margin:0;background:#0f172a;'><pre style='color:#e2e8f0;font:15px/1.45 ui-monospace,"
        f"monospace;padding:24px;white-space:pre-wrap'>{body}</pre></body>"
    )


def caption(img: Image.Image, text: str) -> Image.Image:
    out = Image.new("RGB", (W, H + 44), "#1e293b")
    out.paste(img, (0, 44))
    ImageDraw.Draw(out).text((16, 10), text, fill="#f8fafc", font=ImageFont.load_default(size=20))
    return out


def main() -> None:
    env = {**os.environ, **DEMO_CREDS}
    os.environ.update(DEMO_CREDS)
    shop = start_shop(5000, fixed=False)
    try:
        cmd = [
            "qa-scout",
            "permissions",
            "--no-llm",
            "--format",
            "playwright",
            "--out",
            "/tmp/qa-scout-demo-tests",
        ]
        out = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True).stdout
        summary = [line for line in out.splitlines() if not line.startswith("[")]
        crawl = [
            line for line in out.splitlines() if line.startswith("[crawl]") or line.startswith("[finding]")
        ]
        report = sorted((ROOT / "runs").glob("*-permissions/report.html"))[-1]
        test_file = sorted(Path("/tmp/qa-scout-demo-tests/playwright").glob("customer-can-open*.spec.ts"))[-1]
        frames: list[tuple[Image.Image, int]] = []
        with sync_playwright() as p:
            b = p.chromium.launch()
            page = b.new_page(viewport={"width": W, "height": H})

            def shot(text: str, ms: int, full_scroll: int = 0) -> None:
                if full_scroll:
                    page.mouse.wheel(0, full_scroll)
                    page.wait_for_timeout(200)
                img = Image.open(io.BytesIO(page.screenshot())).convert("RGB")
                frames.append((caption(img, text), ms))

            prompt = "$ qa-scout permissions --no-llm --format playwright"
            page.set_content(terminal_html([prompt]))
            shot("1. Crawl as admin and customer, compare access, run oracles (no LLM needed)", 1500)
            page.set_content(terminal_html([prompt, *crawl]))
            shot("2. Every suspected bug is replayed in a fresh session before it is reported", 2200)
            page.set_content(terminal_html([prompt, *crawl, *summary]))
            shot("3. Confirmed findings + generated tests + HTML report", 2500)
            page.goto(report.as_uri())
            shot("4. The report: severity, role, steps, screenshots, generated tests", 2500)
            page.locator("h2", has_text="Role access matrix").scroll_into_view_if_needed()
            shot("5. Role access matrix: a customer can open /admin/orders", 2500)
            page.set_content(terminal_html(test_file.read_text().splitlines()))
            shot("6. A normal Playwright test (storageState login) that fails until the bug is fixed", 3500)
            b.close()
        images = [f.quantize(colors=128) for f, _ in frames]
        out_path = ROOT / "docs" / "demo.gif"
        images[0].save(
            out_path,
            save_all=True,
            append_images=images[1:],
            duration=[d for _, d in frames],
            loop=0,
            optimize=True,
        )
        print(f"wrote {out_path} ({out_path.stat().st_size // 1024} KB)")
    finally:
        shop.kill()


if __name__ == "__main__":
    main()
