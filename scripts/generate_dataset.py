#!/usr/bin/env python3

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unicodedata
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
OPTION_START_PATTERN = re.compile(r"^([アイウエ工1IlＩｌHＨ])\s*(.*)$")
SUBITEM_START_PATTERN = re.compile(r"^([a-eA-Eａ-ｅｃＣ©])[\s\.、)]*(.*)$")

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


def normalize_key(text: str) -> str:
    return normalize_text(unicodedata.normalize("NFKC", text)).lower()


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
                "ocrLines": sort_question_lines(ocr_lines),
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


def clean_sentence(text: str) -> str:
    return re.sub(r"[。．]+$", "", text.strip())


def cleaned_summary(summary: str) -> str:
    cleaned = summary.strip()
    cleaned = re.sub(r"^[問間]\s*[0-9０-９!！]+\s*", "", cleaned)
    return cleaned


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


def normalize_option_label(label: str) -> str:
    normalized = unicodedata.normalize("NFKC", label)
    if normalized in {"1", "I", "l", "ｌ", "Ｉ", "|"}:
        return "イ"
    if normalized in {"H", "Ｈ"}:
        return "エ"
    if normalized == "工":
        return "エ"
    return normalized


def normalize_subitem_label(label: str) -> str:
    normalized = unicodedata.normalize("NFKC", label)
    if normalized in {"©", "c", "C", "ｃ", "Ｃ"}:
        return "c"
    return normalized.lower()


def is_meta_line(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if stripped.startswith("－") and stripped.endswith("－"):
        return True
    return False


def extract_option_texts(ocr_lines: list[dict]) -> dict[str, str]:
    option_texts: dict[str, list[str]] = {}
    current_label = ""
    current_page_index = -1
    current_y = 0.0
    current_x = 0.0
    options_started = False

    for line in sort_question_lines(ocr_lines):
        text = clean_sentence(line["text"])
        if is_meta_line(text):
            continue

        if options_started and line["pageIndex"] != current_page_index:
            break

        match = OPTION_START_PATTERN.match(text)
        if not match:
            same_page = line["pageIndex"] == current_page_index
            close_enough = 0 <= (current_y - line["y"]) <= 0.08
            similar_indent = line["x"] >= max(0.0, current_x - 0.03)
            if current_label and same_page and close_enough and similar_indent and not QUESTION_PATTERN.match(normalize_text(text)):
                option_texts[current_label].append(text)
                current_y = line["y"]
            else:
                current_label = ""
            continue

        label = normalize_option_label(match.group(1))
        body = clean_sentence(match.group(2))
        current_label = label
        current_page_index = line["pageIndex"]
        current_y = line["y"]
        current_x = line["x"]
        options_started = True
        option_texts.setdefault(label, [])
        if body:
            option_texts[label].append(body)

    joined: dict[str, str] = {}
    for label, parts in option_texts.items():
        compact_parts: list[str] = []
        for part in parts:
            if compact_parts and part == compact_parts[-1]:
                continue
            compact_parts.append(part)
        joined[label] = clean_sentence("".join(compact_parts))
    return joined


def extract_subitems(ocr_lines: list[dict]) -> dict[str, str]:
    subitems: dict[str, list[str]] = {}
    current_label = ""

    for line in sort_question_lines(ocr_lines):
        text = clean_sentence(line["text"])
        if is_meta_line(text):
            continue
        if OPTION_START_PATTERN.match(text):
            break

        match = SUBITEM_START_PATTERN.match(text)
        if match:
            label = normalize_subitem_label(match.group(1))
            body = clean_sentence(match.group(2))
            current_label = label
            subitems.setdefault(label, [])
            if body:
                subitems[label].append(body)
            continue

        if current_label and not QUESTION_PATTERN.match(normalize_text(text)):
            subitems[current_label].append(text)

    return {label: clean_sentence("".join(parts)) for label, parts in subitems.items()}


def extract_correct_option_text(ocr_lines: list[dict], correct_label: str) -> str:
    return extract_option_texts(ocr_lines).get(correct_label, "")


TERM_GLOSSARY = {
    "aml(anti-moneylaundering)": "資金洗浄やテロ資金供与を防ぐために、取引の監視や本人確認を行う取組です。",
    "apiエコノミー": "API を通じて企業やサービス同士が機能やデータを連携し、新しい価値や収益機会を生み出す考え方です。",
    "ble": "Bluetooth Low Energy の略で、低消費電力で近距離通信を行う Bluetooth の仕様です。",
    "cio": "Chief Information Officer の略で、企業の情報戦略や IT 投資を統括する責任者です。",
    "crl": "Certificate Revocation List の略で、失効したデジタル証明書の一覧です。",
    "csirt": "セキュリティ事故に対応するための専門チームで、原因調査や被害拡大防止を担います。",
    "dbms": "データベースを作成、更新、検索、制御するためのソフトウェアです。",
    "devops": "開発と運用が連携し、自動化を取り入れながら継続的に価値提供する考え方です。",
    "dns": "ドメイン名やホスト名と IP アドレスを対応付ける仕組みです。",
    "ea(enterprisearchitecture)": "企業全体の業務とシステムの構造を整理し、あるべき姿と移行計画を明確にする考え方です。",
    "erpシステム": "会計、人事、生産、販売などの基幹業務情報を統合管理するシステムです。",
    "faq": "よくある質問とその回答をまとめたものです。",
    "ftp": "ファイルをネットワーク経由で送受信するためのプロトコルです。",
    "gdpr": "EU の一般データ保護規則で、個人データの取扱いに関するルールを定めています。",
    "gpu": "画像処理を中心に並列計算を高速に行うためのプロセッサです。",
    "ids": "不正アクセスや異常な通信を検知し、管理者へ通知する仕組みです。",
    "isms": "情報セキュリティを継続的に管理・改善するためのマネジメントシステムです。",
    "m2m": "機器同士がネットワーク経由で情報をやり取りする仕組みです。",
    "mtbsi": "IT サービスのインシデントとインシデントの間隔を表す指標です。",
    "ocr": "画像中の文字を認識してテキストデータに変換する技術です。",
    "oss": "ソースコードが公開され、利用や改変、再配布が一定条件の下で認められるソフトウェアです。",
    "pki": "公開鍵暗号方式を用いて、電子証明書の発行や失効管理を行う基盤です。",
    "psk": "無線 LAN の接続時に使う事前共有鍵で、パスフレーズとして設定します。",
    "raido": "複数台のディスクをまとめて利用し、性能向上や冗長化を図る技術です。",
    "rfp": "発注側が目的や要件を整理し、ベンダーに提案を依頼するための文書です。",
    "rpa": "定型的な業務手順をソフトウェアロボットで自動化する仕組みです。",
    "rss": "Web ページの更新情報や要約を配信するためのフォーマットです。",
    "sla": "サービス提供者と利用者の間で、品質や提供水準を取り決めた合意です。",
    "tcp/ip": "インターネットで標準的に使われる通信プロトコル群です。",
    "wpa2": "無線 LAN で用いられる暗号化・認証方式の一つで、WEP より安全性が高い規格です。",
    "リーンスタートアップ": "最小限の製品やサービスで仮説検証を素早く繰り返しながら事業を改善していく手法です。",
    "インバウンド需要": "訪日外国人の消費によって生まれる需要や経済効果を指します。",
    "主成分分析": "多数の変数を少数の指標に要約し、データの傾向を捉えやすくする分析手法です。",
    "フリーミアム": "基本機能を無料で提供し、追加機能や上位機能を有料で提供するビジネスモデルです。",
    "情報リテラシー": "情報を収集、評価、活用し、適切に発信するための基礎的な能力です。",
    "総資本回転率": "総資本を使ってどれだけ効率よく売上を上げたかを示す指標です。",
    "バブルチャート": "三つ以上のデータ項目を、位置や円の大きさで同時に表現できるグラフです。",
    "ipo": "未上場企業が初めて株式を公開し、証券取引所に上場することです。",
    "不正競争防止法": "営業秘密や限定提供データの保護、不正な模倣や表示の防止などを定めた法律です。",
    "bpmn": "業務プロセスを標準化された記法で表現するモデリング手法です。",
    "散布図": "二つの数値データの関係を点で表し、相関の有無や傾向を確認する図です。",
    "リバースエンジニアリング": "既存の製品やプログラムを解析し、設計や仕様を明らかにする手法です。",
    "リファクタリング": "外部仕様を変えずに、内部構造を改善して保守性を高める作業です。",
    "ドライブバイダウンロード": "悪意ある Web サイトを閲覧しただけで、利用者の端末にマルウェアを送り込む攻撃です。",
    "クラスタリング": "複数のコンピュータを連携させて、全体として一つのシステムのように動作させる構成です。",
    "ポジショニング": "競合との違いが伝わるように、自社製品の立ち位置を明確にすることです。",
    "可用性": "必要なときにシステムやサービスを利用できる度合いです。",
    "プロトタイピング": "早い段階で試作品を作り、利用者の要求や使い勝手を確認する開発手法です。",
    "チャットボット": "利用者の質問に対し、ソフトウェアが自動で応答する仕組みです。",
    "基盤モデル": "大量のデータで事前学習され、幅広い用途に転用できる AI モデルです。",
    "レプリケーション": "データベースの内容を複製して、複数の環境で同期させる仕組みです。",
    "ディープラーニング": "多層のニューラルネットワークを使って特徴量を自動学習する機械学習の手法です。",
}


def normalize_prompt_head(summary: str) -> str:
    head = cleaned_summary(summary)
    head = re.sub(r"(として、?(最も)?適切なものはどれか。?)$", "", head)
    head = re.sub(r"(のうち、?(最も)?適切なものはどれか。?)$", "", head)
    head = re.sub(r"(ものはどれか。?)$", "", head)
    head = re.sub(r"(はどれか。?)$", "", head)
    head = re.sub(r"(を何と呼ぶか。?)$", "", head)
    head = re.sub(r"(を何というか。?)$", "", head)
    return clean_sentence(head)


def is_numeric_or_formula(text: str) -> bool:
    normalized = normalize_key(text)
    if not normalized:
        return False
    if re.fullmatch(r"[0-9,./%$*()+\-]+", normalized):
        return True
    if any(symbol in normalized for symbol in ("$", "*", "+", "-", "/", "%")) and re.search(r"\d", normalized):
        return True
    return False


def is_descriptive_phrase(text: str) -> bool:
    cleaned = clean_sentence(text)
    if not cleaned:
        return False
    if any(token in cleaned for token in ("、", "。", "である", "こと", "ため", "よう", "される", "している", "できる", "用いる", "行う", "管理する", "対応する", "仕組み")):
        return True
    if len(cleaned) > 18 and re.search(r"[ぁ-ん]", cleaned):
        return True
    return False


def looks_like_subitem_selection(text: str) -> bool:
    normalized = normalize_key(text)
    return bool(re.fullmatch(r"[a-e](?:[、,，]\s*[a-e]){0,4}", normalized))


def is_term_like(text: str) -> bool:
    cleaned = clean_sentence(text)
    if not cleaned:
        return False
    if is_numeric_or_formula(cleaned):
        return False
    if is_descriptive_phrase(cleaned):
        return False
    if looks_like_subitem_selection(cleaned):
        return False
    if len(cleaned) == 1:
        return False
    if len(cleaned) > 32:
        return False
    return True


def split_subitem_selection(text: str) -> list[str]:
    normalized = normalize_key(text)
    if not looks_like_subitem_selection(normalized):
        return []
    return [part for part in re.split(r"[、,，]", normalized) if part]


def build_subitem_explanation(correct_option_text: str, subitems: dict[str, str]) -> str:
    labels = split_subitem_selection(correct_option_text)
    if not labels:
        return ""

    parts: list[str] = []
    for label in labels:
        description = subitems.get(label, "")
        if description:
            parts.append(f"{label} は「{description}」です")
        else:
            parts.append(f"{label} が該当します")
    selected = "、".join(labels)
    return f"正解の組合せは {selected} で、" + "、".join(parts) + "。"


def build_glossary_note(term: str) -> str:
    return TERM_GLOSSARY.get(normalize_key(term), "")


def build_definition_from_summary(summary: str, correct_option_text: str) -> str:
    summary_text = cleaned_summary(summary)
    answer = clean_sentence(correct_option_text)
    if not answer:
        return ""

    role_match = re.search(r"^(?P<term>.+?)の役割に関する記述", summary_text)
    if role_match:
        term = clean_sentence(role_match.group("term"))
        return f"{term} の役割は、{answer}ことです。"

    function_match = re.search(r"^(?P<term>.+?)の機能として", summary_text)
    if function_match:
        term = clean_sentence(function_match.group("term"))
        return f"{term} の機能は、{answer}ことです。"

    purpose_match = re.search(r"^(?P<term>.+?)の目的として", summary_text)
    if purpose_match:
        term = clean_sentence(purpose_match.group("term"))
        return f"{term} の目的は、{answer}ことです。"

    patterns = [
        r"^(?P<term>.+?)の説明として",
        r"^(?P<term>.+?)に関する記述として",
        r"^(?P<term>.+?)の役割として",
        r"^(?P<term>.+?)の特徴として",
        r"^(?P<term>.+?)の説明は",
    ]
    for pattern in patterns:
        match = re.search(pattern, summary_text)
        if match:
            term = clean_sentence(match.group("term"))
            return f"{term} は、{answer}。"

    list_match = re.search(r"^(?P<head>.+?)として(?P<term>[A-Za-z0-9/]+)がある", summary_text)
    if list_match:
        term = clean_sentence(list_match.group("term"))
        if "デジタル証明書" in summary_text:
            return f"{term} は、{answer}デジタル証明書の情報を公開するリストです。"

    example_match = re.search(r"^(?P<term>.+?)の事例として", summary_text)
    if example_match:
        term = clean_sentence(example_match.group("term"))
        glossary_note = build_glossary_note(term)
        base = f"{answer} は、{term}の事例です。"
        if glossary_note:
            return base + glossary_note
        return base

    if is_term_like(answer):
        head = normalize_prompt_head(summary_text)
        if head and not looks_like_subitem_selection(answer):
            return f"{answer} は、{head}です。"
        glossary_note = build_glossary_note(answer)
        if glossary_note:
            return f"{answer} は、{glossary_note}"
        return ""

    return ""


def build_numeric_explanation(summary: str, correct_option_text: str) -> str:
    answer = clean_sentence(correct_option_text)
    if not is_numeric_or_formula(answer):
        return ""
    return f"表や条件を式に置き換えて計算すると、答えは {answer} になります。"


def build_explanation(
    summary: str,
    correct_label: str,
    correct_option_text: str,
    subitems: dict[str, str],
) -> str:
    summary_text = cleaned_summary(summary)
    sentences = [f"この問題は「{summary_text}」を問う設問です。"]

    if correct_option_text:
        sentences.append(f"正解は{correct_label}で、選択肢は「{correct_option_text}」です。")
    else:
        sentences.append(f"正解は{correct_label}です。")

    detail = build_subitem_explanation(correct_option_text, subitems)
    if not detail:
        detail = build_numeric_explanation(summary_text, correct_option_text)
    if not detail:
        detail = build_definition_from_summary(summary_text, correct_option_text)
    if not detail and correct_option_text:
        glossary_note = build_glossary_note(correct_option_text)
        if glossary_note:
            detail = f"{clean_sentence(correct_option_text)} は、{glossary_note}"

    if detail:
        sentences.append(detail)

    return "".join(sentences)


def enrich_with_answers(questions: list[dict], answers: dict[int, str]) -> list[dict]:
    enriched: list[dict] = []
    for question in questions:
        correct_label = answers[question["questionNumber"]]
        ocr_lines = question.pop("ocrLines")
        correct_option_text = extract_correct_option_text(
            ocr_lines,
            correct_label,
        )
        subitems = extract_subitems(ocr_lines)
        question["correctAnswer"] = correct_label
        question["correctOptionText"] = correct_option_text
        question["explanation"] = build_explanation(
            question["summary"],
            correct_label,
            correct_option_text,
            subitems,
        )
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
