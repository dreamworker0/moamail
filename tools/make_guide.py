"""docs/사용설명서.md → docs/사용설명서.html (브라우저로 여는 사용 설명서)."""
import base64
import hashlib
import os
import re
import sys

import markdown

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from mailfetcher import APP_NAME, VERSION  # noqa: E402

CSS = """
:root { color-scheme: light dark; --fg:#1f2328; --muted:#59636e; --bg:#ffffff; --line:#d1d9e0;
        --soft:#f6f8fa; --accent:#1a73e8; --note:#eef4ff; }
@media (prefers-color-scheme: dark) {
  :root { --fg:#e6edf3; --muted:#9198a1; --bg:#0d1117; --line:#30363d; --soft:#161b22;
          --accent:#6ea8fe; --note:#13233f; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--fg);
       font: 16px/1.75 "Malgun Gothic", "Apple SD Gothic Neo", system-ui, sans-serif;
       word-break: keep-all; overflow-wrap: anywhere; }
main { max-width: 780px; margin: 0 auto; padding: 40px 24px 80px; }
h1 { font-size: 30px; margin: 0 0 8px; }
.ver { color: var(--muted); margin: 0 0 28px; font-size: 14px; }
h2 { font-size: 22px; margin: 44px 0 12px; padding-top: 8px; }
h3 { font-size: 17px; margin: 28px 0 8px; }
hr { border: 0; border-top: 1px solid var(--line); margin: 36px 0 0; }
a { color: var(--accent); }
code { background: var(--soft); border: 1px solid var(--line); border-radius: 5px;
       padding: 1px 5px; font-size: 0.92em; }
blockquote { margin: 14px 0; padding: 10px 16px; background: var(--note);
             border-left: 4px solid var(--accent); border-radius: 0 8px 8px 0; }
blockquote p { margin: 0; }
table { border-collapse: collapse; width: 100%; margin: 12px 0; font-size: 15px; }
th, td { border: 1px solid var(--line); padding: 8px 10px; text-align: left; vertical-align: top; }
th { background: var(--soft); white-space: nowrap; }
li { margin: 4px 0; }
nav { background: var(--soft); border: 1px solid var(--line); border-radius: 10px;
      padding: 12px 20px; margin-bottom: 8px; }
nav ul { margin: 4px 0 0; padding: 0; list-style: none; }
@media print { nav { display: none; } body { font-size: 12pt; } }
"""


def build(src=os.path.join(ROOT, "docs", "사용설명서.md"), dst=None):
    dst = dst or os.path.splitext(src)[0] + ".html"
    with open(src, encoding="utf-8") as f:
        text = f.read()
    md = markdown.Markdown(extensions=["tables", "toc", "sane_lists"],
                           extension_configs={"toc": {"slugify": lambda v, sep: "s-" + hashlib.md5(v.encode()).hexdigest()[:8]}})
    body = md.convert(text)
    # 그림을 HTML 안에 넣어, 설치된 PC에서 images 폴더 없이도 보이게 한다
    def _inline(m):
        path = os.path.join(os.path.dirname(src), m.group(1))
        with open(path, "rb") as f:
            return 'src="data:image/png;base64,' + base64.b64encode(f.read()).decode() + '"'
    body = re.sub(r'src="(images/[^"]+\.png)"', _inline, body)
    # 첫 제목 아래 버전과 목차
    toc = "".join(f'<li><a href="#{t["id"]}">{t["name"]}</a></li>'
                  for t in md.toc_tokens[0]["children"]) if md.toc_tokens else ""
    head, _, rest = body.partition("</h1>")
    body = (f'{head}</h1><p class="ver">{APP_NAME} 버전 {VERSION}</p>'
            f'<nav><strong>목차</strong><ul>{toc}</ul></nav>{rest}')
    html = (f'<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{APP_NAME} 사용 설명서</title><style>{CSS}</style></head>'
            f'<body><main>{body}</main></body></html>')
    with open(dst, "w", encoding="utf-8") as f:
        f.write(html)
    return dst


if __name__ == "__main__":
    print(build())
