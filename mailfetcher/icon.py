"""모아메일 아이콘: 색색 봉투 세 장이 모인 '꾸러미'.

64 격자로 설계하고 크게 그린 뒤 줄여서 부드럽게 만든다.
16~32px처럼 작을 때는 봉투를 키우고 그림자를 줄인 단순한 그림을 쓴다.
상태(확인 중·일시정지·오류)는 오른쪽 아래 작은 표시로 보여 준다.
"""
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter

GRID = 64
BG_TOP, BG_BOTTOM = (91, 91, 240), (168, 85, 247)   # 남보라 → 보라

# (몸통, 덮개)
MINT = ((94, 234, 212), (45, 212, 191))
YELLOW = ((253, 230, 138), (251, 191, 36))
FRONT = ((255, 255, 255), (255, 209, 220))

BADGES = {
    "busy": (34, 197, 94),     # 초록: 확인 중
    "paused": (148, 163, 184),  # 회색: 일시정지
    "error": (239, 68, 68),     # 빨강: 오류
}


def _background(n, k):
    """둥근 사각형 + 대각선 그라데이션 + 위쪽 은은한 광택."""
    g = Image.new("RGB", (2, 2))
    g.putpixel((0, 0), BG_TOP)
    g.putpixel((1, 1), BG_BOTTOM)
    mid = tuple((a + b) // 2 for a, b in zip(BG_TOP, BG_BOTTOM))
    g.putpixel((1, 0), mid)
    g.putpixel((0, 1), mid)
    grad = g.resize((n, n), Image.BILINEAR).convert("RGBA")
    mask = Image.new("L", (n, n), 0)
    ImageDraw.Draw(mask).rounded_rectangle((2 * k, 2 * k, 62 * k, 62 * k), radius=15 * k, fill=255)
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)
    gloss = Image.new("L", (n, n), 0)
    ImageDraw.Draw(gloss).ellipse((-10 * k, -34 * k, 74 * k, 26 * k), fill=30)
    gloss = gloss.filter(ImageFilter.GaussianBlur(5 * k))
    gloss = Image.composite(gloss, Image.new("L", (n, n), 0), mask)
    img.alpha_composite(Image.merge("RGBA", (*[Image.new("L", (n, n), 255)] * 3, gloss)))
    return img


def _envelope(w, h, colors, k, r=3.2):
    body, flap = colors
    W, H = int(w * k), int(h * k)
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(im).rounded_rectangle((0, 0, W - 1, H - 1), radius=r * k, fill=body + (255,))
    shape = im.getchannel("A")
    for pts, alpha in (([(0, H), (W * 0.5, H * 0.45), (W, H)], 90),     # 아래 접힌 면
                       ([(0, 0), (W, 0), (W * 0.5, H * 0.58)], 255)):   # 위 덮개
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(layer).polygon(pts, fill=flap + (alpha,))
        layer.putalpha(Image.composite(layer.getchannel("A"), Image.new("L", (W, H), 0), shape))
        im.alpha_composite(layer)
    return im


def _place(img, layer, cx, cy, k, angle=0, shadow=0.28, blur=2.2, off=1.6):
    if angle:
        layer = layer.rotate(angle, resample=Image.BICUBIC, expand=True)
    x, y = int(cx * k - layer.width / 2), int(cy * k - layer.height / 2)
    if shadow:
        pad = int(blur * k * 3)
        sh = Image.new("RGBA", (layer.width + pad * 2, layer.height + pad * 2), (10, 20, 60, 0))
        a = layer.getchannel("A").point(lambda v: int(v * shadow))
        alpha = Image.new("L", sh.size, 0)
        alpha.paste(a, (pad, pad))
        sh.putalpha(alpha.filter(ImageFilter.GaussianBlur(blur * k)))
        img.alpha_composite(sh, (x - pad, y - pad + int(off * k)))
    img.alpha_composite(layer, (x, y))


def _badge(img, state, k, small=False):
    color = BADGES.get(state)
    if not color:
        return
    # 작은 그림에서는 표시를 키운다 (64 격자 기준 지름 24 → 32)
    big = 32 if small else 24
    x0 = 64 - big
    u = big / 24 * k  # 표시 안쪽 1칸

    def b(a, c, e, f):
        return (x0 * k + a * u, x0 * k + c * u, x0 * k + e * u, x0 * k + f * u)
    d = ImageDraw.Draw(img)
    d.ellipse(b(0, 0, 24, 24), fill=(255, 255, 255, 255))
    d.ellipse(b(3, 3, 21, 21), fill=color + (255,))
    if state == "paused":
        d.rounded_rectangle(b(7.5, 7, 10.5, 17), radius=u, fill="white")
        d.rounded_rectangle(b(13.5, 7, 16.5, 17), radius=u, fill="white")
    elif state == "error":
        d.rounded_rectangle(b(10.5, 6, 13.5, 14), radius=1.4 * u, fill="white")
        d.ellipse(b(10.5, 15.2, 13.5, 18.2), fill="white")


def _draw(state, small, n=512):
    k = n / GRID
    img = _background(n, k)
    if small:
        # 작게 보일 때: 봉투를 키우고 기울기를 줄여 또렷하게
        _place(img, _envelope(32, 23, MINT, k), 22, 24, k, angle=14, shadow=0.15, blur=1.2)
        _place(img, _envelope(32, 23, YELLOW, k), 42, 24, k, angle=-14, shadow=0.15, blur=1.2)
        _place(img, _envelope(42, 30, FRONT, k), 32, 39, k, shadow=0.25, blur=1.4)
    else:
        _place(img, _envelope(30, 21, MINT, k), 24, 27, k, angle=16, shadow=0.22)
        _place(img, _envelope(30, 21, YELLOW, k), 40, 27, k, angle=-16, shadow=0.22)
        _place(img, _envelope(34, 24, FRONT, k), 32, 38, k, shadow=0.32)
    _badge(img, state, k, small)
    return img


@lru_cache(maxsize=32)
def make_icon(state="ok", size=64):
    """state: ok · busy · paused · error. 32px 이하는 작은 크기용 그림."""
    big = _draw(state, small=size <= 32)
    if size < 128:
        big = big.resize((size * 4, size * 4), Image.LANCZOS)
    return big.resize((size, size), Image.LANCZOS)


def save_ico(path):
    """exe·설치 파일용 .ico (16~256px, 크기마다 알맞은 그림)."""
    sizes = [256, 128, 64, 48, 32, 24, 16]
    imgs = [make_icon("ok", s) for s in sizes]
    imgs[0].save(path, format="ICO", sizes=[(s, s) for s in sizes], append_images=imgs[1:])
