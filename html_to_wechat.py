#!/usr/bin/env python3

import argparse
import re
from io import BytesIO
from pathlib import Path

from PIL import Image
from playwright.sync_api import (
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)


DEFAULT_LAYOUT_WIDTH = 1920
DEFAULT_VIEWPORT_HEIGHT = 2200
DEFAULT_MAX_OUTPUT_WIDTH = 1080
DEFAULT_MAX_OUTPUT_HEIGHT = 60000
DEFAULT_BOTTOM_MARGIN = 180
DEFAULT_JPEG_QUALITY = 60

# Overlap helps prevent a thin missing strip between stitched screenshots.
CAPTURE_OVERLAP = 120


def get_document_height(page) -> int:
    """Return the complete height of the rendered HTML document."""
    return int(
        page.evaluate(
            """
            () => Math.max(
                document.body ? document.body.scrollHeight : 0,
                document.body ? document.body.offsetHeight : 0,
                document.documentElement.scrollHeight,
                document.documentElement.offsetHeight,
                document.documentElement.clientHeight
            )
            """
        )
    )


def infer_expected_last_year(html_path: Path):
    """
    Infer the final requested year from a filename such as:
    konico-2022-2026-anime-report.html
    """
    match = re.search(r"(?<!\\d)(\\d{4})-(\\d{4})(?!\\d)", html_path.stem)
    if match:
        return int(match.group(2))
    return None


def prepare_page(page) -> None:
    """Disable animations and force every image to use its real source eagerly."""

    page.add_style_tag(
        content="""
            html, body {
                scroll-behavior: auto !important;
            }

            html {
                scrollbar-width: none !important;
            }

            ::-webkit-scrollbar {
                display: none !important;
            }

            *,
            *::before,
            *::after {
                animation: none !important;
                transition: none !important;
                caret-color: transparent !important;
            }

            img {
                content-visibility: visible !important;
            }
        """
    )

    page.evaluate(
        """
        () => {
            document.querySelectorAll("img").forEach((image) => {
                image.loading = "eager";
                image.decoding = "sync";
                image.fetchPriority = "high";

                const realSource =
                    image.getAttribute("data-src") ||
                    image.getAttribute("data-original") ||
                    image.getAttribute("data-lazy-src") ||
                    image.getAttribute("data-url");

                if (realSource && image.getAttribute("src") !== realSource) {
                    image.setAttribute("src", realSource);
                }

                const realSourceSet =
                    image.getAttribute("data-srcset") ||
                    image.getAttribute("data-lazy-srcset");

                if (realSourceSet) {
                    image.setAttribute("srcset", realSourceSet);
                }
            });
        }
        """
    )


def get_entry_information(page) -> dict:
    """
    Locate report entries independently of whether their cover images loaded.

    Subject links are the most reliable markers because the generated report
    contains links such as https://bgm.tv/subject/12345. Image/card selectors
    are used as fallbacks.
    """

    return page.evaluate(
        """
        () => {
            const visibleRect = (element) => {
                const style = window.getComputedStyle(element);
                const rect = element.getBoundingClientRect();

                if (
                    style.display === "none" ||
                    style.visibility === "hidden" ||
                    Number.parseFloat(style.opacity || "1") === 0
                ) {
                    return null;
                }

                return {
                    left: rect.left + window.scrollX,
                    right: rect.right + window.scrollX,
                    top: rect.top + window.scrollY,
                    bottom: rect.bottom + window.scrollY,
                    width: rect.width,
                    height: rect.height
                };
            };

            const subjectLinks = Array.from(
                document.querySelectorAll(
                    'a[href*="/subject/"], a[href*="bgm.tv/subject/"]'
                )
            );

            const coverImages = Array.from(
                document.querySelectorAll(
                    'img.cover, img[class*="cover"], .cover img'
                )
            );

            let markers = [...subjectLinks, ...coverImages];

            if (markers.length === 0) {
                markers = Array.from(document.querySelectorAll("img"))
                    .filter((image) => {
                        const rect = image.getBoundingClientRect();
                        const ratio =
                            rect.height > 0 ? rect.width / rect.height : 0;

                        return (
                            rect.width >= 30 &&
                            rect.height >= 40 &&
                            ratio >= 0.35 &&
                            ratio <= 1.2
                        );
                    });
            }

            const uniqueMarkers = Array.from(new Set(markers));
            const rects = uniqueMarkers
                .map(visibleRect)
                .filter((rect) => rect !== null);

            const allText = document.body ? document.body.innerText : "";
            const years = Array.from(
                new Set(
                    (allText.match(/(?:19|20)\\d{2}/g) || [])
                        .map(Number)
                )
            ).sort((a, b) => a - b);

            const allImages = Array.from(document.images);
            const loadedImages = allImages.filter(
                (image) => image.complete && image.naturalWidth > 0
            );
            const failedImages = allImages.filter(
                (image) => image.complete && image.naturalWidth === 0
            );

            return {
                markerCount: uniqueMarkers.length,
                subjectLinkCount: subjectLinks.length,
                coverImageCount: coverImages.length,
                loadedImageCount: loadedImages.length,
                failedImageCount: failedImages.length,
                top: rects.length
                    ? Math.floor(Math.min(...rects.map((rect) => rect.top)))
                    : 0,
                bottom: rects.length
                    ? Math.ceil(Math.max(...rects.map((rect) => rect.bottom)))
                    : 0,
                years
            };
        }
        """
    )


def wait_for_visible_images(page, timeout: int = 15000) -> None:
    """Wait for and decode images that currently intersect the viewport."""

    try:
        page.wait_for_function(
            """
            () => {
                const images = Array.from(document.images).filter((image) => {
                    const rect = image.getBoundingClientRect();
                    const style = window.getComputedStyle(image);

                    return (
                        style.display !== "none" &&
                        style.visibility !== "hidden" &&
                        rect.width > 2 &&
                        rect.height > 2 &&
                        rect.bottom > -200 &&
                        rect.top < window.innerHeight + 200
                    );
                });

                return images.every((image) => image.complete);
            }
            """,
            timeout=timeout,
        )
    except PlaywrightTimeoutError:
        pass

    page.evaluate(
        """
        async () => {
            const images = Array.from(document.images).filter((image) => {
                const rect = image.getBoundingClientRect();

                return (
                    rect.bottom > -200 &&
                    rect.top < window.innerHeight + 200 &&
                    image.complete &&
                    image.naturalWidth > 0
                );
            });

            await Promise.all(
                images.map((image) => image.decode().catch(() => null))
            );
        }
        """
    )

    page.wait_for_timeout(250)


def scroll_through_entire_document(page, viewport_height: int) -> None:
    """
    Scroll through the complete document, not merely the currently loaded
    image bounds. This prevents later years from being skipped when unloaded
    covers initially have no height.
    """

    step = max(600, viewport_height - 300)
    stable_passes = 0
    previous_height = -1
    previous_loaded = -1

    # Repeat because loading images may increase or rearrange the page height.
    for pass_number in range(1, 5):
        document_height = get_document_height(page)
        y = 0

        print(
            f"Preload pass {pass_number}: "
            f"scrolling through {document_height} pixels"
        )

        while y < document_height:
            page.evaluate("(position) => window.scrollTo(0, position)", y)
            wait_for_visible_images(page)
            y += step

            # The page can become taller while images load.
            document_height = max(document_height, get_document_height(page))

        final_scroll = max(0, document_height - viewport_height)
        page.evaluate(
            "(position) => window.scrollTo(0, position)",
            final_scroll,
        )
        wait_for_visible_images(page)

        info = get_entry_information(page)
        new_height = get_document_height(page)
        loaded = int(info["loadedImageCount"])

        print(
            f"After pass {pass_number}: "
            f"document={new_height}, "
            f"entries={info['markerCount']}, "
            f"loaded images={loaded}, "
            f"failed images={info['failedImageCount']}"
        )

        if new_height == previous_height and loaded == previous_loaded:
            stable_passes += 1
        else:
            stable_passes = 0

        previous_height = new_height
        previous_loaded = loaded

        if stable_passes >= 1:
            break

    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(700)


def retry_failed_images(page, attempts: int = 2) -> None:
    """Retry broken remote images without altering successful images."""

    for attempt in range(1, attempts + 1):
        failed_count = int(
            page.evaluate(
                """
                () => Array.from(document.images)
                    .filter(
                        (image) =>
                            image.complete &&
                            image.naturalWidth === 0 &&
                            image.src
                    ).length
                """
            )
        )

        if failed_count == 0:
            return

        print(
            f"Retrying {failed_count} failed images "
            f"(attempt {attempt}/{attempts})"
        )

        page.evaluate(
            """
            () => {
                Array.from(document.images)
                    .filter(
                        (image) =>
                            image.complete &&
                            image.naturalWidth === 0 &&
                            image.src
                    )
                    .forEach((image) => {
                        const source = image.src;
                        image.removeAttribute("src");
                        void image.offsetHeight;
                        image.src = source;
                    });
            }
            """
        )

        page.wait_for_timeout(2500)


def determine_capture_height(
    page,
    bottom_margin: int,
    expected_last_year,
) -> tuple[int, int, dict]:
    """
    Determine the final report bottom using all subject-entry markers.

    This is more reliable than using only successfully loaded cover images.
    """

    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(400)

    document_height = get_document_height(page)
    info = get_entry_information(page)

    marker_bottom = int(info["bottom"])
    capture_height = (
        min(document_height, marker_bottom + bottom_margin)
        if marker_bottom > 0
        else document_height
    )

    if expected_last_year is not None:
        years = [int(year) for year in info["years"]]
        if expected_last_year not in years:
            print(
                f"Warning: the text '{expected_last_year}' was not found "
                "in the rendered page. The HTML itself may not contain "
                "that year."
            )
        else:
            print(f"Verified that year {expected_last_year} exists in the page.")

    return document_height, capture_height, info


def create_capture_positions(
    capture_height: int,
    viewport_height: int,
) -> list[int]:
    """Return overlapping viewport positions covering the report."""

    if capture_height <= viewport_height:
        return [0]

    step = max(200, viewport_height - CAPTURE_OVERLAP)
    maximum_scroll = max(0, capture_height - viewport_height)

    positions = list(range(0, maximum_scroll + 1, step))

    if not positions:
        positions = [0]

    if positions[-1] != maximum_scroll:
        positions.append(maximum_scroll)

    return positions


def capture_and_stitch(
    html_path: Path,
    output_path: Path,
    layout_width: int,
    viewport_height: int,
    max_output_width: int,
    max_output_height: int,
    bottom_margin: int,
    jpeg_quality: int,
) -> None:
    """Render a long HTML report and save it as one tall JPEG."""

    expected_last_year = infer_expected_last_year(html_path)
    failed_requests = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True,
            args=[
                "--allow-file-access-from-files",
                "--disable-web-security",
            ],
        )

        context = browser.new_context(
            viewport={
                "width": layout_width,
                "height": viewport_height,
            },
            device_scale_factor=1,
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/126.0.0.0 Safari/537.36"
            ),
        )

        page = context.new_page()
        page.on(
            "requestfailed",
            lambda request: failed_requests.append(request.url),
        )

        print(f"Opening: {html_path}")

        page.goto(
            html_path.as_uri(),
            wait_until="domcontentloaded",
            timeout=120000,
        )

        prepare_page(page)

        try:
            page.evaluate(
                """
                async () => {
                    if (document.fonts && document.fonts.ready) {
                        await document.fonts.ready;
                    }
                }
                """
            )
        except Exception:
            pass

        scroll_through_entire_document(
            page=page,
            viewport_height=viewport_height,
        )

        retry_failed_images(page)

        # One more pass allows retried images and the final year to render.
        scroll_through_entire_document(
            page=page,
            viewport_height=viewport_height,
        )

        document_height, capture_height, info = determine_capture_height(
            page=page,
            bottom_margin=bottom_margin,
            expected_last_year=expected_last_year,
        )

        scale = min(
            max_output_width / layout_width,
            max_output_height / capture_height,
            1.0,
        )

        output_width = max(1, round(layout_width * scale))
        output_height = max(1, round(capture_height * scale))

        print()
        print(f"Document height:       {document_height}")
        print(f"Last entry bottom:     {info['bottom']}")
        print(f"Capture height:        {capture_height}")
        print(f"Subject links found:   {info['subjectLinkCount']}")
        print(f"Entry markers found:   {info['markerCount']}")
        print(f"Loaded images:         {info['loadedImageCount']}")
        print(f"Failed images:         {info['failedImageCount']}")
        print(f"Years found:           {info['years']}")
        print(f"Final image:           {output_width} x {output_height}")
        print()

        combined = Image.new(
            mode="RGB",
            size=(output_width, output_height),
            color="black",
        )

        positions = create_capture_positions(
            capture_height=capture_height,
            viewport_height=viewport_height,
        )

        pasted_until = 0

        for index, requested_y in enumerate(positions, start=1):
            page.evaluate(
                "(position) => window.scrollTo(0, position)",
                requested_y,
            )
            page.wait_for_timeout(150)
            wait_for_visible_images(page)

            actual_y = int(page.evaluate("Math.round(window.scrollY)"))

            screenshot_bytes = page.screenshot(
                full_page=False,
                animations="disabled",
                caret="hide",
            )

            source_top = 0

            # Remove the overlap already pasted by the preceding screenshot.
            if actual_y < pasted_until:
                source_top = pasted_until - actual_y

            usable_bottom = min(
                viewport_height,
                capture_height - actual_y,
            )

            if usable_bottom <= source_top:
                continue

            with Image.open(BytesIO(screenshot_bytes)) as screenshot:
                screenshot = screenshot.convert("RGB")
                screenshot = screenshot.crop(
                    (
                        0,
                        source_top,
                        min(layout_width, screenshot.width),
                        min(usable_bottom, screenshot.height),
                    )
                )

                source_document_top = actual_y + source_top
                source_document_bottom = actual_y + usable_bottom

                destination_top = round(source_document_top * scale)
                destination_bottom = round(source_document_bottom * scale)
                resized_height = max(
                    1,
                    destination_bottom - destination_top,
                )

                screenshot = screenshot.resize(
                    (output_width, resized_height),
                    Image.Resampling.LANCZOS,
                )

                combined.paste(screenshot, (0, destination_top))

            pasted_until = max(pasted_until, actual_y + usable_bottom)

            print(
                f"Captured {index}/{len(positions)} "
                f"at y={actual_y}"
            )

        context.close()
        browser.close()

    combined.save(
        output_path,
        format="JPEG",
        quality=jpeg_quality,
        optimize=True,
        progressive=True,
    )

    print()
    print(f"Saved: {output_path}")

    if failed_requests:
        unique_failed = list(dict.fromkeys(failed_requests))
        print(
            f"Warning: {len(unique_failed)} network requests failed."
        )
        for url in unique_failed[:20]:
            print(f"  {url}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Render a very long Bangumi HTML report as one tall JPEG "
            "for WeChat Moments."
        )
    )

    parser.add_argument(
        "html_file",
        help="Path to the generated HTML report",
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Optional output JPEG path",
    )
    parser.add_argument(
        "--layout-width",
        type=int,
        default=DEFAULT_LAYOUT_WIDTH,
        help=f"Browser rendering width; default {DEFAULT_LAYOUT_WIDTH}",
    )
    parser.add_argument(
        "--viewport-height",
        type=int,
        default=DEFAULT_VIEWPORT_HEIGHT,
        help=f"Capture viewport height; default {DEFAULT_VIEWPORT_HEIGHT}",
    )
    parser.add_argument(
        "--max-width",
        type=int,
        default=DEFAULT_MAX_OUTPUT_WIDTH,
        help=f"Maximum output width; default {DEFAULT_MAX_OUTPUT_WIDTH}",
    )
    parser.add_argument(
        "--max-height",
        type=int,
        default=DEFAULT_MAX_OUTPUT_HEIGHT,
        help=f"Maximum output height; default {DEFAULT_MAX_OUTPUT_HEIGHT}",
    )
    parser.add_argument(
        "--bottom-margin",
        type=int,
        default=DEFAULT_BOTTOM_MARGIN,
        help=f"Pixels retained after the final entry; default {DEFAULT_BOTTOM_MARGIN}",
    )
    parser.add_argument(
        "--quality",
        type=int,
        default=DEFAULT_JPEG_QUALITY,
        help=f"JPEG quality from 1 to 95; default {DEFAULT_JPEG_QUALITY}",
    )

    args = parser.parse_args()

    html_path = Path(args.html_file).expanduser().resolve()

    if not html_path.exists():
        raise FileNotFoundError(f"HTML file not found: {html_path}")

    if not html_path.is_file():
        raise ValueError(f"HTML path is not a file: {html_path}")

    if args.output:
        output_path = Path(args.output).expanduser().resolve()
    else:
        output_path = html_path.with_name(
            f"{html_path.stem}-wechat.jpg"
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)

    capture_and_stitch(
        html_path=html_path,
        output_path=output_path,
        layout_width=max(320, args.layout_width),
        viewport_height=max(600, args.viewport_height),
        max_output_width=max(320, args.max_width),
        max_output_height=max(1000, args.max_height),
        bottom_margin=max(0, args.bottom_margin),
        jpeg_quality=max(1, min(95, args.quality)),
    )


if __name__ == "__main__":
    main()
