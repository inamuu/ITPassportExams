#!/usr/bin/env python3

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageOps


ROOT = Path(__file__).resolve().parent.parent
PDF_DIR = ROOT / "pdf"
BUILD_DIR = ROOT / ".build"
TMP_DIR = ROOT / "tmp" / "dataset"
SITE_DIR = ROOT / "site"
ASSET_DIR = SITE_DIR / "assets" / "questions"
DATA_DIR = SITE_DIR / "data"
OCR_BINARY = BUILD_DIR / "ocr_pages"
TEXT_BINARY = BUILD_DIR / "extract_pdf_text"

QUESTION_PATTERN = re.compile(r"^[問間]\s*(\d{1,3})(?!から)")
ANSWER_PATTERN = re.compile(r"問\s*(\d{1,3})\s*([アイウエ])")
OPTION_PATTERN = re.compile(r"^[アイウエ]\s*(.+)$")

LEFT_RIGHT_PADDING = 24
TOP_PADDING = 28
BOTTOM_PADDING = 20
HEADER_MARGIN = 24
FOOTER_MARGIN = 100
TRIM_BORDER = 16


@dataclass(frozen=True)
class QuestionStart:
    number: int
    page_index: int
    top_px: int


def run(command: list[str], cwd: Path | None = None) -> None:
    subprocess.run(command, cwd=cwd or ROOT, check=True)


def ensure_tools() -> None:
    for tool in ("gs", "swiftc"):
        if shutil.which(tool) is None:
            raise RuntimeError(f"`{tool}` が見つかりません。")


def compile_ocr_tool() -> None:
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    run(
        [
            "swiftc",
            "-O",
            str(ROOT / "scripts" / "ocr_pages.swift"),
            "-o",
            str(OCR_BINARY),
        ]
    )
    run(
        [
            "swiftc",
            "-O",
            str(ROOT / "scripts" / "extract_pdf_text.swift"),
            "-o",
            str(TEXT_BINARY),
        ]
    )


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", "", text)


def normalize_question_number(number: int, seen_numbers: set[int]) -> int:
    candidate = number
    while candidate > 100:
        candidate //= 10
        if 1 <= candidate <= 100 and candidate not in seen_numbers:
            return candidate
    return number


def render_question_pages(question_pdf: Path, output_dir: Path) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    existing = sorted(output_dir.glob("page-*.png"))
    if existing:
        return existing
    output_pattern = output_dir / "page-%03d.png"
    run(
        [
            "gs",
            "-q",
            "-dNOPAUSE",
            "-dBATCH",
            "-sDEVICE=pnggray",
            "-r180",
            f"-sOutputFile={output_pattern}",
            str(question_pdf),
        ]
    )
    return sorted(output_dir.glob("page-*.png"))


def run_ocr(page_paths: list[Path], output_path: Path) -> list[dict]:
    if output_path.exists():
        return json.loads(output_path.read_text(encoding="utf-8"))

    result = subprocess.run(
        [str(OCR_BINARY), *map(str, page_paths)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    output_path.write_text(result.stdout, encoding="utf-8")
    return json.loads(result.stdout)


def extract_answers(answer_pdf: Path) -> dict[int, str]:
    result = subprocess.run(
        [str(TEXT_BINARY), str(answer_pdf)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    text = result.stdout
    answers = {int(number): answer for number, answer in ANSWER_PATTERN.findall(text)}
    if len(answers) != 100:
        raise RuntimeError(f"{answer_pdf.name} から 100 問分の解答を抽出できませんでした: {len(answers)}")
    return answers


def obs_top_px(observation: dict, image_height: int) -> int:
    return round((1 - (observation["y"] + observation["height"])) * image_height)


def obs_bottom_px(observation: dict, image_height: int) -> int:
    return round((1 - observation["y"]) * image_height)


def sorted_observations(observations: Iterable[dict]) -> list[dict]:
    return sorted(
        observations,
        key=lambda observation: (
            -round(observation["y"] + (observation["height"] / 2), 3),
            observation["x"],
        ),
    )


def detect_question_starts(page_results: list[dict]) -> list[QuestionStart]:
    starts: list[QuestionStart] = []
    seen_numbers: set[int] = set()

    for page_index, page_result in enumerate(page_results[1:], start=1):
        for observation in sorted_observations(page_result["observations"]):
            text = observation["text"].strip()
            compact = normalize_text(text)
            match = QUESTION_PATTERN.match(compact)
            if not match:
                continue
            raw_number = int(match.group(1))
            if seen_numbers and any(mark in compact for mark in ("!", "！")):
                candidate_with_nine = (raw_number * 10) + 9
                if candidate_with_nine == max(seen_numbers) + 1:
                    raw_number = candidate_with_nine
            number = normalize_question_number(raw_number, seen_numbers)
            if number in seen_numbers:
                continue
            seen_numbers.add(number)
            starts.append(
                QuestionStart(
                    number=number,
                    page_index=page_index,
                    top_px=obs_top_px(observation, page_result["imageHeight"]),
                )
            )

    starts.sort(key=lambda start: start.number)
    if len(starts) != 100:
        raise RuntimeError(f"問題番号を 100 件抽出できませんでした: {len(starts)}")

    expected_numbers = list(range(1, 101))
    actual_numbers = [start.number for start in starts]
    if actual_numbers != expected_numbers:
        raise RuntimeError("問題番号の並びが崩れています。OCR 結果を確認してください。")

    return starts


def trim_image(image: Image.Image) -> Image.Image:
    grayscale = image.convert("L")
    inverted = ImageOps.invert(grayscale)
    threshold = inverted.point(lambda value: 255 if value > 16 else 0)
    bbox = threshold.getbbox()
    if not bbox:
        return image

    left, top, right, bottom = bbox
    left = max(0, left - TRIM_BORDER)
    top = max(0, top - TRIM_BORDER)
    right = min(image.width, right + TRIM_BORDER)
    bottom = min(image.height, bottom + TRIM_BORDER)
    return image.crop((left, top, right, bottom))


def crop_segments(
    starts: list[QuestionStart],
    page_results: list[dict],
    rendered_pages: list[Path],
    year: str,
) -> list[dict]:
    ASSET_DIR.joinpath(year).mkdir(parents=True, exist_ok=True)
    questions: list[dict] = []

    for index, start in enumerate(starts):
        next_start = starts[index + 1] if index + 1 < len(starts) else None
        segments: list[tuple[int, int, int]] = []

        if next_start and next_start.page_index == start.page_index:
            segments.append((start.page_index, max(0, start.top_px - TOP_PADDING), max(HEADER_MARGIN, next_start.top_px - BOTTOM_PADDING)))
        else:
            last_page_index = next_start.page_index if next_start else len(page_results) - 1
            segments.append(
                (
                    start.page_index,
                    max(0, start.top_px - TOP_PADDING),
                    page_results[start.page_index]["imageHeight"] - FOOTER_MARGIN,
                )
            )
            for page_index in range(start.page_index + 1, last_page_index):
                segments.append(
                    (
                        page_index,
                        HEADER_MARGIN,
                        page_results[page_index]["imageHeight"] - FOOTER_MARGIN,
                    )
                )
            if next_start:
                segments.append(
                    (
                        next_start.page_index,
                        HEADER_MARGIN,
                        max(HEADER_MARGIN, next_start.top_px - BOTTOM_PADDING),
                    )
                )

        cropped_images: list[Image.Image] = []
        ocr_lines: list[dict] = []

        for page_index, top, bottom in segments:
            page_path = rendered_pages[page_index]
            with Image.open(page_path) as page_image:
                segment = page_image.crop((LEFT_RIGHT_PADDING, top, page_image.width - LEFT_RIGHT_PADDING, bottom))
                cropped_images.append(segment.convert("L"))

            image_height = page_results[page_index]["imageHeight"]
            for observation in page_results[page_index]["observations"]:
                line_top = obs_top_px(observation, image_height)
                line_bottom = obs_bottom_px(observation, image_height)
                if line_bottom < top or line_top > bottom:
                    continue
                ocr_lines.append(
                    {
                        "pageIndex": page_index,
                        "text": observation["text"].strip(),
                        "x": observation["x"],
                        "y": observation["y"],
                        "height": observation["height"],
                    }
                )

        if len(cropped_images) == 1:
            combined = cropped_images[0]
        else:
            width = max(image.width for image in cropped_images)
            height = sum(image.height for image in cropped_images)
            combined = Image.new("L", (width, height), color=255)
            current_top = 0
            for image in cropped_images:
                combined.paste(image, (0, current_top))
                current_top += image.height

        trimmed = trim_image(combined)
        question_path = ASSET_DIR / year / f"q{start.number:03d}.webp"
        trimmed.save(question_path, format="WEBP", quality=84, method=6)

        summary = build_summary(start.number, ocr_lines)

        questions.append(
            {
                "id": f"{year}-{start.number:03d}",
                "year": year,
                "questionNumber": start.number,
                "image": f"assets/questions/{year}/q{start.number:03d}.webp",
                "summary": summary,
                "ocrLines": [line["text"] for line in sort_question_lines(ocr_lines)],
            }
        )

    return questions


def sort_question_lines(lines: list[dict]) -> list[dict]:
    return sorted(
        lines,
        key=lambda line: (
            line["pageIndex"],
            -round(line["y"] + (line["height"] / 2), 3),
            line["x"],
        ),
    )


def looks_like_option_line(text: str) -> bool:
    compact = normalize_text(text)
    if compact.startswith(("ア", "イ", "ウ", "エ")):
        return True
    if compact.startswith(("a", "b", "c", "d", "A", "B", "C", "D")):
        return True
    return False


def build_summary(number: int, lines: list[dict]) -> str:
    buffer = ""

    for line in sort_question_lines(lines):
        text = line["text"].strip()
        if not text:
            continue
        if text.startswith("－") and text.endswith("－"):
            continue
        if looks_like_option_line(text):
            break
        if buffer:
            buffer += text
        else:
            buffer = text

        compact = normalize_text(buffer)
        compact = re.sub(rf"^[問間]\s*{number}", "", compact)
        compact = compact.lstrip("：: 　")
        if "。" in compact and len(compact) >= 24:
            return compact.split("。", 1)[0] + "。"
        if len(compact) >= 96:
            return compact[:96] + "…"

    compact = normalize_text(buffer)
    compact = re.sub(rf"^[問間]\s*{number}", "", compact)
    compact = compact.lstrip("：: 　")
    return compact[:96] + ("…" if len(compact) > 96 else "")


def extract_correct_option_text(ocr_lines: list[dict], correct_label: str) -> str:
    for line in sort_question_lines(ocr_lines):
        text = normalize_text(line["text"])
        match = OPTION_PATTERN.match(text)
        if not match:
            continue
        label = text[0]
        if label != correct_label:
            continue
        option_text = match.group(1).strip()
        if 1 <= len(option_text) <= 80:
            return option_text
    return ""


def build_explanation(summary: str, correct_label: str, correct_option_text: str) -> str:
    if correct_option_text:
        return f"この問題は「{summary}」を問う設問です。正解は{correct_label}で、選択肢「{correct_option_text}」が条件に合います。"
    return f"この問題は「{summary}」を問う設問です。正解は{correct_label}です。"


def enrich_with_answers(questions: list[dict], answers: dict[int, str]) -> list[dict]:
    enriched: list[dict] = []
    for question in questions:
        correct_label = answers[question["questionNumber"]]
        correct_option_text = extract_correct_option_text(
            [
                {"pageIndex": 0, "text": text, "x": 0, "y": 0, "height": 0}
                for text in question.pop("ocrLines")
            ],
            correct_label,
        )
        question["correctAnswer"] = correct_label
        question["correctOptionText"] = correct_option_text
        question["explanation"] = build_explanation(question["summary"], correct_label, correct_option_text)
        enriched.append(question)
    return enriched


def clear_output() -> None:
    SITE_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ASSET_DIR.mkdir(parents=True, exist_ok=True)


def main() -> None:
    ensure_tools()
    compile_ocr_tool()
    clear_output()
    TMP_DIR.mkdir(parents=True, exist_ok=True)

    exams: list[dict] = []
    all_questions: list[dict] = []

    for question_pdf in sorted(PDF_DIR.glob("*_qs.pdf")):
        stem = question_pdf.name.replace("_qs.pdf", "")
        year = stem[:4]
        answer_pdf = PDF_DIR / f"{stem}_ans.pdf"
        if not answer_pdf.exists():
            raise RuntimeError(f"{answer_pdf.name} が見つかりません。")

        year_tmp_dir = TMP_DIR / year
        page_dir = year_tmp_dir / "pages"
        ocr_path = year_tmp_dir / "ocr.json"

        page_paths = render_question_pages(question_pdf, page_dir)
        page_results = run_ocr(page_paths, ocr_path)
        starts = detect_question_starts(page_results)
        questions = crop_segments(starts, page_results, page_paths, year)
        answers = extract_answers(answer_pdf)
        questions = enrich_with_answers(questions, answers)

        exams.append(
            {
                "id": year,
                "label": f"{year}年度",
                "questionCount": len(questions),
            }
        )
        all_questions.extend(questions)

    payload = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "exams": exams,
        "questions": all_questions,
    }
    (DATA_DIR / "questions.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
