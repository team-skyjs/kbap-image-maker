#!/usr/bin/env python3
"""K-Bap 음식 이미지 배치 생성기.

dishes.json의 각 항목으로 프롬프트 템플릿의 {dish_en}, {vessel}을 치환해
OpenAI Images API로 이미지를 생성하고 output/ 에 저장한다.
이미지 한 장마다 토큰 사용량과 비용(USD/KRW)을 출력하고 results.csv에 기록한다.

사용 예:
    uv run generate.py                          # dishes.json 전체 생성
    uv run generate.py --model gpt-image-2      # 고품질 모델로
    uv run generate.py --limit 2 --force        # 앞 2개만, 기존 파일 덮어쓰기
"""

import argparse
import base64
import csv
import json
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from openai import OpenAI

PROMPT_TEMPLATE = (
    "Hyper-realistic top-down (90-degree overhead) close-up food photography of {dish_en} "
    "in a {vessel} the dish fills the entire frame, only a thin rim of neutral table visible, "
    "soft even daylight, vibrant fresh ingredients, ultra-detailed, appetizing, 1:1, "
    "no text, no hands"
)

# USD per 1M tokens — https://developers.openai.com/api/docs/pricing (2026-07 기준)
PRICING = {
    "gpt-image-2":      {"text_in": 5.00, "image_in": 8.00, "image_out": 30.00},
    "gpt-image-1.5":    {"text_in": 5.00, "image_in": 8.00, "image_out": 32.00},
    "gpt-image-1-mini": {"text_in": 2.00, "image_in": 2.50, "image_out": 8.00},
}

FALLBACK_USD_KRW = 1400.0
CSV_FIELDS = [
    "timestamp", "id", "model", "quality", "size",
    "text_in_tokens", "image_in_tokens", "image_out_tokens", "total_tokens",
    "cost_usd", "cost_krw", "file",
]


def fetch_usd_krw() -> tuple[float, str]:
    """실시간 USD→KRW 환율을 조회하고, 실패하면 고정값으로 대체한다."""
    try:
        with urllib.request.urlopen("https://open.er-api.com/v6/latest/USD", timeout=5) as resp:
            rate = json.load(resp)["rates"]["KRW"]
            return float(rate), "live (open.er-api.com)"
    except Exception:
        return FALLBACK_USD_KRW, f"fallback (fixed {FALLBACK_USD_KRW})"


def cost_usd(model: str, usage) -> float:
    """usage 객체의 토큰 수와 모델 단가로 실비(USD)를 계산한다."""
    p = PRICING[model]
    details = getattr(usage, "input_tokens_details", None)
    text_in = getattr(details, "text_tokens", usage.input_tokens) if details else usage.input_tokens
    image_in = getattr(details, "image_tokens", 0) if details else 0
    return (
        text_in * p["text_in"]
        + image_in * p["image_in"]
        + usage.output_tokens * p["image_out"]
    ) / 1_000_000


def generate_one(client: OpenAI, prompt: str, args, retries: int = 3):
    """이미지 1장 생성. 일시적 오류는 지수 백오프로 재시도한다."""
    for attempt in range(1, retries + 1):
        try:
            return client.images.generate(
                model=args.model,
                prompt=prompt,
                size=args.size,
                quality=args.quality,
                output_format=args.format,
                n=1,
            )
        except Exception as e:
            if attempt == retries:
                raise
            wait = 2 ** attempt
            print(f"    ⚠ 시도 {attempt} 실패({e}), {wait}초 후 재시도...")
            time.sleep(wait)


def main() -> int:
    parser = argparse.ArgumentParser(description="K-Bap 음식 이미지 배치 생성기")
    parser.add_argument("--dishes", default="dishes.json", help="입력 JSON 파일")
    parser.add_argument("--out", default="output", help="이미지 저장 디렉토리")
    parser.add_argument("--model", default="gpt-image-1-mini", choices=sorted(PRICING))
    parser.add_argument("--quality", default="medium", choices=["low", "medium", "high", "auto"])
    parser.add_argument("--size", default="1024x1024",
                        choices=["1024x1024", "1024x1536", "1536x1024", "auto"])
    parser.add_argument("--format", default="png", choices=["png", "webp", "jpeg"])
    parser.add_argument("--limit", type=int, default=None, help="앞에서 N개만 생성")
    parser.add_argument("--force", action="store_true", help="기존 파일이 있어도 다시 생성")
    args = parser.parse_args()

    dishes = json.loads(Path(args.dishes).read_text(encoding="utf-8"))
    if args.limit:
        dishes = dishes[: args.limit]

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    usd_krw, rate_source = fetch_usd_krw()
    print(f"모델: {args.model} | 품질: {args.quality} | 크기: {args.size}")
    print(f"환율: 1 USD = {usd_krw:,.2f} KRW — {rate_source}")
    print(f"대상: {len(dishes)}개\n")

    client = OpenAI()  # OPENAI_API_KEY 환경변수 사용

    csv_path = Path("results.csv")
    write_header = not csv_path.exists()
    total_usd = 0.0
    total_tokens = 0
    generated = 0

    with csv_path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if write_header:
            writer.writeheader()

        for i, dish in enumerate(dishes, 1):
            dest = out_dir / f"{dish['id']}.{args.format}"
            label = f"[{i}/{len(dishes)}] {dish['name_ko']} ({dish['id']})"
            if dest.exists() and not args.force:
                print(f"{label} — 이미 존재, 건너뜀")
                continue

            prompt = PROMPT_TEMPLATE.format(dish_en=dish["dish_en"], vessel=dish["vessel"])
            print(f"{label} 생성 중...")
            t0 = time.monotonic()
            resp = generate_one(client, prompt, args)
            elapsed = time.monotonic() - t0

            dest.write_bytes(base64.b64decode(resp.data[0].b64_json))

            u = resp.usage
            details = getattr(u, "input_tokens_details", None)
            text_in = getattr(details, "text_tokens", u.input_tokens) if details else u.input_tokens
            image_in = getattr(details, "image_tokens", 0) if details else 0
            usd = cost_usd(args.model, u)
            krw = usd * usd_krw
            total_usd += usd
            total_tokens += u.total_tokens
            generated += 1

            print(f"    저장: {dest} ({elapsed:.1f}s)")
            print(f"    토큰: 입력 {u.input_tokens}(텍스트 {text_in}/이미지 {image_in}) "
                  f"+ 출력 {u.output_tokens} = 총 {u.total_tokens}")
            print(f"    비용: ${usd:.6f} ≈ ₩{krw:,.2f}\n")

            writer.writerow({
                "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "id": dish["id"],
                "model": args.model,
                "quality": args.quality,
                "size": args.size,
                "text_in_tokens": text_in,
                "image_in_tokens": image_in,
                "image_out_tokens": u.output_tokens,
                "total_tokens": u.total_tokens,
                "cost_usd": f"{usd:.6f}",
                "cost_krw": f"{krw:.2f}",
                "file": str(dest),
            })
            f.flush()

    print("=" * 52)
    print(f"완료: {generated}장 생성 | 총 {total_tokens:,} 토큰")
    print(f"총 비용: ${total_usd:.6f} ≈ ₩{total_usd * usd_krw:,.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
