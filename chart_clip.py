"""Shamlardan 1080x1920 tahlil klipi yasaydi. render(candles, marks, out)"""
import os
import subprocess

import imageio_ffmpeg
import matplotlib
from PIL import Image, ImageDraw, ImageFont

W, H, FPS = 1080, 1920, 30
FONT = os.path.join(matplotlib.get_data_path(), "fonts", "ttf", "DejaVuSans-Bold.ttf")
F = lambda s: ImageFont.truetype(FONT, s)


def render(c, m, out, title="CPI tahlili", note="Moliyaviy maslahat emas."):
    """c: [(o,h,l,c)], m: eqh=(i1,i2,narx), choch=(i1,i2,narx), fvg=(i,past,yuqori), entry_i, entry, sl, tp (SELL)"""
    lo = min(min(x[2] for x in c), m['tp'])
    hi = max(max(x[1] for x in c), m['sl'])
    X = lambda i: 60 + i * (900 / len(c))
    Y = lambda p: 1620 - (p - lo) / (hi - lo) * 1200
    cw = 900 / len(c) * 0.62
    p = subprocess.Popen(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast",
         "-pix_fmt", "yuv420p", out], stdin=subprocess.PIPE)
    total = int(len(c) * 0.32 * FPS) + 3 * FPS
    for f in range(total):
        t = f / (0.32 * FPS)
        n = min(int(t) + 1, len(c))
        part = min(t - int(t), 1) if t < len(c) else 1
        im = Image.new("RGB", (W, H), (19, 23, 36))
        d = ImageDraw.Draw(im, "RGBA")
        d.text((60, 110), title, font=F(64), fill="white")
        d.text((60, 200), note, font=F(28), fill=(150, 160, 180))
        e = m['entry_i']
        if n > e:
            d.rectangle([X(e), Y(m['sl']), X(len(c)), Y(m['entry'])], fill=(255, 255, 255, 35))
            d.rectangle([X(e), Y(m['entry']), X(len(c)), Y(m['tp'])], fill=(60, 120, 255, 50))
            for lab, v in (("SL", m['sl']), ("SELL", m['entry']), ("TP", m['tp'])):
                d.text((X(len(c)) + 8, Y(v) - 16), lab, font=F(28), fill="white")
        for i, (o, h, l, cl) in enumerate(c[:n]):
            if i == n - 1:
                h, l, cl = o + (h - o) * part, o + (l - o) * part, o + (cl - o) * part
            col = (240, 244, 255) if cl >= o else (80, 140, 245)
            x = X(i) + cw / 2
            d.line([x, Y(h), x, Y(l)], fill=(130, 140, 165), width=3)
            d.rectangle([X(i), Y(max(o, cl)), X(i) + cw, max(Y(min(o, cl)), Y(max(o, cl)) + 2)], fill=col)
        for key, lab in (("eqh", "EQH"), ("choch", "CHoCH")):
            a, b, v = m[key]
            if n > b:
                d.line([X(a), Y(v), X(b) + cw, Y(v)], fill=(110, 150, 255), width=3)
                d.text((X(b) - 40, Y(v) - 40 if key == "eqh" else Y(v) + 10), lab, font=F(30), fill=(130, 170, 255))
        i, a, b = m['fvg']
        if n > i + 1:
            d.rectangle([X(i - 1), Y(b), X(i + 6), Y(a)], fill=(40, 200, 160, 70))
            d.text((X(i - 1) - 85, Y((a + b) / 2) - 16), "FVG", font=F(30), fill=(60, 220, 180))
        end = "Savdo hali ochiq"
        for o, h, l, cl in c[e + 1:]:
            if h >= m['sl']:
                end = "Narx SL ga yetdi"
                break
            if l <= m['tp']:
                end = "Narx TP ga yetdi"
                break
        cap = ("Tepada teng choʻqqilar (EQH)" if n <= m['choch'][1] else "Struktura oʻzgardi (CHoCH)" if n <= e
               else "FVG ga qaytish: SELL zonasi" if t < len(c) else end)
        d.text((W / 2, 1760), cap, font=F(46), fill="white", anchor="mm")
        p.stdin.write(im.tobytes())
    p.stdin.close()
    assert p.wait() == 0
