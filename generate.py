#!/usr/bin/env python3
"""K-Bap 음식 이미지 배치 생성기.

dishes.json의 각 항목으로 프롬프트 템플릿의 {dish_en}, {vessel}을 치환해
OpenAI Images API로 이미지를 생성하고 output/ 에 저장한다.
이미지 한 장마다 토큰 사용량과 비용(USD/KRW)을 출력하고 results.csv에 기록한다.

사용 예:
    uv run generate.py                          # dishes.json 전체 생성
    uv run generate.py --model gpt-image-2      # 고품질 모델로
    uv run generate.py --limit 2 --force        # 앞 2개만, 기존 파일 덮어쓰기
    uv run generate.py --ab kimchi-jjigae,sotteok-sotteok --size 1536x1024
                                                # 지정 음식을 3개 모델 전부로 생성해 비용 비교
"""

import argparse
import base64
import csv
import json
import os
import sys
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from openai import OpenAI

PROMPT_TEMPLATE = (
    "Natural food photograph of {dish_en} in a {vessel}, "
    "as if casually taken by a person with a real camera, "
    "high angle of about 70 degrees, the dish centered and nearly filling the square frame "
    "on a clean table, soft natural light, shallow depth of field with a softly blurred "
    "background, warm appetizing colors. Looks like a genuine photo, but avoid extreme "
    "close-up detail — no macro texture emphasis, no wet slimy sheen, no stringy or fibrous "
    "detail that could look unappetizing. Not an illustration or 3D render. "
    "1:1, no text, no watermark, no hands, no people. "
    "If {dish_en} is a beverage or alcohol, show only the drink served in its {vessel}, "
    "nothing else in the frame — no food"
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


def load_dotenv(path: Path = Path(".env")) -> None:
    """`.env` 파일이 있으면 KEY=VALUE 줄을 환경변수로 로드한다(기존 값 우선)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"'))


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


def generate_one(client: OpenAI, model: str, prompt: str, args, retries: int = 3):
    """이미지 1장 생성. 일시적 오류는 지수 백오프로 재시도한다."""
    for attempt in range(1, retries + 1):
        try:
            return client.images.generate(
                model=model,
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
    parser.add_argument("--ab", default=None, metavar="ID1,ID2",
                        help="지정한 음식 id들을 모든 모델로 생성해 비교(A/B 테스트)")
    parser.add_argument("--only", default=None, metavar="ID1,ID2",
                        help="지정한 음식 id들만 생성(단일 모델)")
    args = parser.parse_args()

    load_dotenv()
    dishes = json.loads(Path(args.dishes).read_text(encoding="utf-8"))

    if args.only:
        wanted = [s.strip() for s in args.only.split(",") if s.strip()]
        by_id = {d["id"]: d for d in dishes}
        missing = [w for w in wanted if w not in by_id]
        if missing:
            print(f"dishes.json에 없는 id: {missing}", file=sys.stderr)
            return 1
        dishes = [by_id[w] for w in wanted]

    if args.ab:
        wanted = [s.strip() for s in args.ab.split(",") if s.strip()]
        by_id = {d["id"]: d for d in dishes}
        missing = [w for w in wanted if w not in by_id]
        if missing:
            print(f"dishes.json에 없는 id: {missing}", file=sys.stderr)
            return 1
        dishes = [by_id[w] for w in wanted]
        models = sorted(PRICING)
        out_dir = Path(args.out) / "ab"
    else:
        if args.limit:
            dishes = dishes[: args.limit]
        models = [args.model]
        out_dir = Path(args.out)

    out_dir.mkdir(parents=True, exist_ok=True)

    usd_krw, rate_source = fetch_usd_krw()
    print(f"모델: {', '.join(models)} | 품질: {args.quality} | 크기: {args.size}")
    print(f"환율: 1 USD = {usd_krw:,.2f} KRW — {rate_source}")
    print(f"대상: 음식 {len(dishes)}개 × 모델 {len(models)}개\n")

    client = OpenAI()  # OPENAI_API_KEY 환경변수(.env 지원) 사용
    per_model = {m: {"usd": 0.0, "tokens": 0, "seconds": 0.0, "count": 0} for m in models}

    csv_path = Path("results.csv")
    write_header = not csv_path.exists()
    total_usd = 0.0
    total_tokens = 0
    generated = 0

    with csv_path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if write_header:
            writer.writeheader()

        manifest_path = Path("manifest.json")
        manifest = (json.loads(manifest_path.read_text(encoding="utf-8"))
                    if manifest_path.exists() else {})

        jobs = [(dish, model) for dish in dishes for model in models]
        for i, (dish, model) in enumerate(jobs, 1):
            label = f"[{i}/{len(jobs)}] {dish['name_ko']}"
            if args.ab:
                dest = out_dir / f"{dish['id']}--{model}.{args.format}"
                previous = [dest] if dest.exists() else []
            else:
                # 파일명 규칙: {pk}_{uuid16}.{fmt} — pk로 추적, uuid로 유일성/캐시무효화
                previous = sorted(out_dir.glob(f"{dish['pk']}_*.{args.format}"))
                dest = out_dir / f"{dish['pk']}_{uuid.uuid4().hex[:16]}.{args.format}"
                label += f" (pk={dish['pk']})"
            if previous and not args.force:
                print(f"{label} — 이미 존재({previous[0].name}), 건너뜀")
                continue

            prompt = PROMPT_TEMPLATE.format(dish_en=dish["dish_en"], vessel=dish["vessel"])
            print(f"{label} 생성 중...")
            t0 = time.monotonic()
            resp = generate_one(client, model, prompt, args)
            elapsed = time.monotonic() - t0

            dest.write_bytes(base64.b64decode(resp.data[0].b64_json))
            for old in previous:  # --force 재생성 시 이전 uuid 파일 정리
                if old != dest:
                    old.unlink()

            u = resp.usage
            details = getattr(u, "input_tokens_details", None)
            text_in = getattr(details, "text_tokens", u.input_tokens) if details else u.input_tokens
            image_in = getattr(details, "image_tokens", 0) if details else 0
            usd = cost_usd(model, u)
            krw = usd * usd_krw
            total_usd += usd
            total_tokens += u.total_tokens
            generated += 1
            pm = per_model[model]
            pm["usd"] += usd
            pm["tokens"] += u.total_tokens
            pm["seconds"] += elapsed
            pm["count"] += 1

            print(f"    저장: {dest} ({elapsed:.1f}s)")
            print(f"    토큰: 입력 {u.input_tokens}(텍스트 {text_in}/이미지 {image_in}) "
                  f"+ 출력 {u.output_tokens} = 총 {u.total_tokens}")
            print(f"    비용: ${usd:.6f} ≈ ₩{krw:,.2f}\n")

            created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            if not args.ab:
                cdn_base = os.environ.get("CDN_BASE_URL", "")
                manifest[str(dish["pk"])] = {
                    "pk": dish["pk"],
                    "id": dish["id"],
                    "name_ko": dish["name_ko"],
                    "filename": dest.name,
                    "url": f"{cdn_base}{dest.name}" if cdn_base else None,
                    "model": model,
                    "quality": args.quality,
                    "size": args.size,
                    "created_at": created_at,
                }
                manifest_path.write_text(
                    json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

            writer.writerow({
                "timestamp": created_at,
                "id": dish["id"],
                "model": model,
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

    print("=" * 60)
    print(f"완료: {generated}장 생성 | 총 {total_tokens:,} 토큰")
    print(f"총 비용: ${total_usd:.6f} ≈ ₩{total_usd * usd_krw:,.2f}")

    if args.ab and generated:
        print(f"\n{'모델':<18}{'장수':>4}{'평균토큰':>10}{'평균시간':>9}"
              f"{'장당 USD':>12}{'장당 KRW':>12}")
        for m in models:
            pm = per_model[m]
            if not pm["count"]:
                continue
            n = pm["count"]
            print(f"{m:<18}{n:>4}{pm['tokens'] / n:>10,.0f}{pm['seconds'] / n:>8.1f}s"
                  f"{pm['usd'] / n:>12.6f}{pm['usd'] / n * usd_krw:>12,.2f}")
        est = {m: per_model[m]["usd"] / per_model[m]["count"] * 110
               for m in models if per_model[m]["count"]}
        print("\n110개 전체 예상 비용:")
        for m, v in est.items():
            print(f"  {m:<18} ${v:.2f} ≈ ₩{v * usd_krw:,.0f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
