#!/usr/bin/env python3
"""K-Bap 이미지 메이커 웹 UI.

uv run app.py 실행 후 http://127.0.0.1:8000 접속.
음식명을 줄바꿈으로 나열해 넣으면 한 장씩 생성해 지정한 폴더에 저장한다.
파일명 규칙: {sha256(음식명)[:12]}_{uuid16}.png — 이름 기반 키라 DB pk와 무관.
"""

import base64
import hashlib
import json
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

from openai import OpenAI

from generate import cost_usd, generate_one, load_dotenv

PROMPT_TEMPLATE = (
    "Natural food photograph of {name}, as if casually taken by a person with a real camera, "
    "high angle of about 70 degrees, the dish centered and nearly filling the square frame "
    "on a clean table, soft natural light, shallow depth of field with a softly blurred "
    "background, warm appetizing colors. Looks like a genuine photo, but avoid extreme "
    "close-up detail — no macro texture emphasis, no wet slimy sheen, no stringy or fibrous "
    "detail that could look unappetizing. Not an illustration or 3D render. "
    "1:1, no text, no watermark, no hands, no people. "
    "If {name} is a beverage or alcohol, show only the drink served in its typical glass "
    "or bottle, nothing else in the frame — no food"
)

HTML = """<!doctype html>
<meta charset="utf-8">
<title>K-Bap 이미지 메이커</title>
<style>
  body{font-family:sans-serif;max-width:900px;margin:2rem auto;padding:0 1rem}
  textarea{width:100%;height:10rem;box-sizing:border-box}
  input,select,button{padding:.4rem}
  #grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:1rem;margin-top:1rem}
  #grid img{width:100%;border-radius:8px}
  .err{color:#c00}
</style>
<h1>K-Bap 이미지 메이커</h1>
<p>음식명을 한 줄에 하나씩 입력</p>
<textarea id="names" placeholder="김치찌개&#10;비빔밥&#10;떡볶이"></textarea>
<details>
  <summary>프롬프트 수정 ({name} 자리에 음식명이 들어감)</summary>
  <textarea id="prompt" style="height:7rem">__PROMPT__</textarea>
</details>
<p>
  저장 폴더 <input id="out" value="output" size="28">
  모델 <select id="model"><option>gpt-image-1-mini</option><option>gpt-image-1.5</option><option>gpt-image-2</option></select>
  품질 <select id="quality"><option>medium</option><option>low</option><option>high</option></select>
  크기 <select id="size"><option>1024x1024</option><option>1024x1536</option><option>1536x1024</option></select>
  <label><input type="checkbox" id="force"> 덮어쓰기</label>
  <button id="go">생성</button>
</p>
<div id="status"></div>
<div id="grid"></div>
<script>
const $ = id => document.getElementById(id);
$('go').onclick = async () => {
  const names = $('names').value.split('\\n').map(s => s.trim()).filter(Boolean);
  if (!names.length) return alert('음식명을 입력하세요');
  $('go').disabled = true;
  $('grid').innerHTML = '';
  let done = 0, cost = 0;
  for (const name of names) {
    $('status').textContent = `생성 중... ${done}/${names.length} (${name})`;
    try {
      const r = await fetch('/generate', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({name, prompt: $('prompt').value, out_dir: $('out').value,
                              model: $('model').value, quality: $('quality').value,
                              size: $('size').value, force: $('force').checked}),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error);
      cost += d.cost_usd;
      const note = d.skipped ? '기존 파일 (스킵)' : '$' + d.cost_usd.toFixed(4);
      $('grid').insertAdjacentHTML('beforeend',
        `<figure><img src="data:image/png;base64,${d.b64}">` +
        `<figcaption>${name}<br><small>${d.file} · ${note}</small></figcaption></figure>`);
    } catch (e) {
      $('grid').insertAdjacentHTML('beforeend', `<figure class="err">${name}: ${e.message}</figure>`);
    }
    done++;
  }
  $('status').textContent = `완료 ${done}/${names.length} · 총 $${cost.toFixed(4)}`;
  $('go').disabled = false;
};
</script>
"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self._send(200, HTML.replace("__PROMPT__", PROMPT_TEMPLATE).encode(),
                   "text/html; charset=utf-8")

    def do_POST(self):
        if self.path != "/generate":
            return self._send(404, b'{"error": "not found"}')
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            name = req["name"].strip()
            out_dir = Path(req["out_dir"]).expanduser()
            out_dir.mkdir(parents=True, exist_ok=True)
            key = hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]

            previous = sorted(out_dir.glob(f"{key}_*.png"))
            if previous and not req.get("force"):
                b64 = base64.b64encode(previous[0].read_bytes()).decode()
                return self._send(200, json.dumps(
                    {"file": str(previous[0]), "cost_usd": 0, "b64": b64, "skipped": True}).encode())

            opts = SimpleNamespace(size=req["size"], quality=req["quality"], format="png")
            template = req.get("prompt") or PROMPT_TEMPLATE
            # ponytail: .format 대신 replace — 사용자 프롬프트에 다른 중괄호가 있어도 안전
            resp = generate_one(client, req["model"], template.replace("{name}", name), opts)
            dest = out_dir / f"{key}_{uuid.uuid4().hex[:16]}.png"
            b64 = resp.data[0].b64_json
            dest.write_bytes(base64.b64decode(b64))
            for old in previous:  # 덮어쓰기 시 이전 uuid 파일 정리
                old.unlink()
            self._send(200, json.dumps(
                {"file": str(dest), "cost_usd": cost_usd(req["model"], resp.usage), "b64": b64}).encode())
        except Exception as e:
            self._send(500, json.dumps({"error": str(e)}).encode())

    def _send(self, code, body, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):  # 요청 로그 소음 제거
        pass


if __name__ == "__main__":
    load_dotenv()
    client = OpenAI()
    print("K-Bap 이미지 메이커: http://127.0.0.1:8000")
    HTTPServer(("127.0.0.1", 8000), Handler).serve_forever()
