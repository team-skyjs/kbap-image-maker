# kbap-image-maker

K-Bap용 음식 이미지 배치 생성기. `dishes.json`의 각 항목으로 프롬프트 템플릿의
`{dish_en}`, `{vessel}` 변수를 치환해 OpenAI Images API(`/v1/images/generations`)로
이미지를 생성하고 `output/`에 저장한다. 장당 토큰 사용량과 비용(USD/KRW)을
콘솔에 출력하고 `results.csv`에 누적 기록한다.

## 준비

```bash
export OPENAI_API_KEY=sk-...   # 또는 ~/.zshrc에 추가
uv sync
```

## 실행

```bash
uv run generate.py                          # dishes.json 전체 (기본: gpt-image-1-mini, medium, 1024x1024)
uv run generate.py --model gpt-image-2      # 최고 품질 모델
uv run generate.py --quality high           # 품질 올리기 (출력 토큰↑ = 비용↑)
uv run generate.py --limit 1                # 앞 1개만 테스트
uv run generate.py --force                  # 기존 이미지 덮어쓰기
```

이미 `output/<id>.png`가 있는 항목은 건너뛰므로, `dishes.json`에 항목을
추가하고 재실행하면 새 항목만 생성된다.

## 비용 계산 방식

GPT 이미지 모델은 장당 고정가가 아니라 **토큰 과금**이다. 응답의 `usage`
객체(텍스트 입력 / 이미지 입력 / 이미지 출력 토큰)에 아래 단가(USD per 1M tokens,
2026-07 기준)를 곱해 실비를 계산한다:

| 모델 | 텍스트 입력 | 이미지 입력 | 이미지 출력 |
|---|---|---|---|
| gpt-image-2 | $5.00 | $8.00 | $30.00 |
| gpt-image-1.5 | $5.00 | $8.00 | $32.00 |
| gpt-image-1-mini | $2.00 | $2.50 | $8.00 |

단가가 바뀌면 `generate.py`의 `PRICING` 테이블을 수정하면 된다.
환율은 실행 시 open.er-api.com 에서 실시간 조회하고, 실패하면 1400원으로 대체한다.

## dishes.json 형식

```json
{ "id": "bibimbap", "name_ko": "비빔밥", "dish_en": "Korean bibimbap with ...", "vessel": "stone bowl (dolsot)" }
```

- `id`: 저장 파일명(`output/<id>.png`)
- `dish_en` / `vessel`: 프롬프트 템플릿에 치환되는 변수
