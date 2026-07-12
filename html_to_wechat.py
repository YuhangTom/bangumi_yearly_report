#!/usr/bin/env python3

import argparse
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright


def capture_full_html(html_path: Path, output_path: Path) -> None:
    """Capture the complete HTML page as one tall PNG."""

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)

        page = browser.new_page(
            viewport={
                "width": 1920,
                "height": 1080,
            },
            device_scale_factor=1,
        )

        page.goto(
            html_path.as_uri(),
            wait_until="load",
            timeout=120_000,
        )

        # Scroll through the page so that any lazy-loaded images are requested.
        page.evaluate(
            """
            async () => {
                await new Promise((resolve) => {
                    let currentPosition = 0;
                    const distance = 1000;

                    const timer = setInterval(() => {
                        const pageHeight =
                            document.documentElement.scrollHeight;

                        window.scrollBy(0, distance);
                        currentPosition += distance;

                        if (
                            currentPosition >=
                            pageHeight - window.innerHeight
                        ) {
                            clearInterval(timer);
                            window.scrollTo(0, 0);
                            resolve();
                        }
                    }, 100);
                });
            }
            """
        )

        # Wait until all images have either loaded or failed.
        try:
            page.wait_for_function(
                """
                () => Array.from(document.images)
                    .every((image) => image.complete)
                """,
                timeout=120_000,
            )
        except Exception:
            print("Warning: some images may not have finished loading.")

        page.screenshot(
            path=str(output_path),
            full_page=True,
            animations="disabled",
        )

        browser.close()


def make_wechat_copy(
    original_path: Path,
    output_path: Path,
    target_width: int = 1080,
) -> None:
    """Shrink the screenshot while preserving its complete height."""

    with Image.open(original_path) as image:
        image = image.convert("RGB")

        if image.width > target_width:
            scale = target_width / image.width
            target_height = round(image.height * scale)

            image = image.resize(
                (target_width, target_height),
                Image.Resampling.LANCZOS,
            )

        # JPEG is much smaller and more suitable for uploading to WeChat.
        image.save(
            output_path,
            format="JPEG",
            quality=60,
            optimize=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Save a complete HTML report as one tall WeChat image."
    )
    parser.add_argument(
        "html_file",
        help="Path to the generated HTML report",
    )
    args = parser.parse_args()

    html_path = Path(args.html_file).resolve()

    if not html_path.exists():
        raise FileNotFoundError(f"HTML file not found: {html_path}")

    full_png = html_path.with_name(f"{html_path.stem}-full.png")
    wechat_jpg = html_path.with_name(f"{html_path.stem}-wechat.jpg")

    print(f"Capturing: {html_path}")
    capture_full_html(html_path, full_png)
    print(f"Full-resolution PNG saved: {full_png}")

    make_wechat_copy(full_png, wechat_jpg)
    print(f"WeChat version saved: {wechat_jpg}")


if __name__ == "__main__":
    main()