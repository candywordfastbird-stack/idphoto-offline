# -*- coding: utf-8 -*-
"""生成应用图标：assets/app.ico（多尺寸）与 assets/app.png（1024 预览）

设计：蓝色渐变圆角方块 + 白色证件照卡片（内含蓝底人像剪影）+ 底部白/红/蓝三色底色圆点。
用法：python assets/make_icon.py
"""
import os
from PIL import Image, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
S = 1024          # 输出主尺寸
SS = 2            # 超采样倍数
W = S * SS


def lerp(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def rounded_mask(size, radius):
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    return m


def build():
    # ---------- 背景：蓝色垂直渐变圆角方块
    top, bot = (64, 140, 255), (23, 74, 196)
    grad = Image.new("RGB", (W, W))
    gd = ImageDraw.Draw(grad)
    for y in range(W):
        gd.line([(0, y), (W, y)], fill=lerp(top, bot, y / float(W - 1)))
    img = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    img.paste(grad, (0, 0), rounded_mask(W, int(W * 0.225)))

    # 顶部柔和高光
    hl = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(hl).ellipse([-W * 0.25, -W * 0.55, W * 1.25, W * 0.42],
                               fill=(255, 255, 255, 30))
    hl = hl.filter(ImageFilter.GaussianBlur(W * 0.04))
    hl.putalpha(Image.composite(hl.getchannel("A"), Image.new("L", (W, W), 0),
                                rounded_mask(W, int(W * 0.225))))
    img.alpha_composite(hl)

    # ---------- 白色证件照卡片（带投影）
    cw, ch = int(W * 0.53), int(W * 0.645)
    cx, cy = W // 2, int(W * 0.455)
    card_box = [cx - cw // 2, cy - ch // 2, cx + cw // 2, cy + ch // 2]
    radius = int(cw * 0.115)

    shadow = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [card_box[0] + int(W * 0.010), card_box[1] + int(W * 0.022),
         card_box[2] + int(W * 0.010), card_box[3] + int(W * 0.022)],
        radius=radius, fill=(8, 24, 72, 120))
    shadow = shadow.filter(ImageFilter.GaussianBlur(W * 0.020))
    img.alpha_composite(shadow)

    card_mask = rounded_mask(W, radius)  # 占位，下面按卡片区域重新生成
    cm = Image.new("L", (W, W), 0)
    ImageDraw.Draw(cm).rounded_rectangle(card_box, radius=radius, fill=255)

    card = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(card).rounded_rectangle(card_box, radius=radius, fill=(255, 255, 255, 255))
    img.alpha_composite(card)

    # ---------- 卡片内：蓝底人像剪影（头 + 肩，裁切在卡片圆角内）
    T = card_box[1]
    bust = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bust)
    face = (37, 99, 235, 255)          # 亮蓝
    # 肩膀（大椭圆，底部被卡片裁掉）
    sh_rx, sh_ry = int(cw * 0.42), int(ch * 0.52)
    sh_cy = int(T + ch * 1.06)
    bd.ellipse([cx - sh_rx, sh_cy - sh_ry, cx + sh_rx, sh_cy + sh_ry], fill=face)
    # 头部
    hr = int(cw * 0.185)
    hcy = int(T + ch * 0.40)
    bd.ellipse([cx - hr, hcy - hr, cx + hr, hcy + hr], fill=face)
    # 领口小三角留白（西装领的暗示）：用亮色细三角
    collar = (147, 197, 253, 255)
    bd.polygon([(cx - int(cw * 0.075), T + int(ch * 0.60)),
                (cx + int(cw * 0.075), T + int(ch * 0.60)),
                (cx, T + int(ch * 0.74))], fill=collar)
    # 把剪影裁进卡片
    clipped = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    clipped.paste(bust, (0, 0), Image.composite(bust.getchannel("A"), Image.new("L", (W, W), 0), cm))
    # 卡片内顶部再叠一层浅蓝渐变背景带（让白卡里是「蓝底照片」）
    inner_bg = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ig = ImageDraw.Draw(inner_bg)
    ig.rounded_rectangle(card_box, radius=radius, fill=(224, 238, 255, 255))
    inner_bg.putalpha(Image.composite(inner_bg.getchannel("A"), Image.new("L", (W, W), 0), cm))
    # 卡片白色外框：用白色粗描边覆盖内底边缘
    frame = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(frame).rounded_rectangle(
        [card_box[0], card_box[1], card_box[2], card_box[3]],
        radius=radius, outline=(255, 255, 255, 255), width=int(cw * 0.075))
    # 先贴内底（浅蓝），再贴剪影，再贴白框（形成白色相纸边框）
    img.alpha_composite(inner_bg)
    img.alpha_composite(clipped)
    img.alpha_composite(frame)

    # ---------- 底部三色底色圆点：白 / 红 / 蓝
    dots = [(255, 255, 255, 255), (255, 59, 48, 255), (147, 197, 253, 255)]
    dr = int(W * 0.031)
    dy = int(W * 0.905)
    gap = int(W * 0.092)
    dd = ImageDraw.Draw(img)
    for i, col in enumerate(dots):
        dx = cx + (i - 1) * gap
        dd.ellipse([dx - dr - int(W * 0.008), dy - dr - int(W * 0.008),
                    dx + dr + int(W * 0.008), dy + dr + int(W * 0.008)],
                   fill=(255, 255, 255, 235))
        dd.ellipse([dx - dr, dy - dr, dx + dr, dy + dr], fill=col)

    # ---------- 降采样输出
    out = img.resize((S, S), Image.LANCZOS)
    png_path = os.path.join(HERE, "app.png")
    out.save(png_path)
    ico_path = os.path.join(HERE, "app.ico")
    out.save(ico_path, format="ICO",
             sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)])
    return png_path, ico_path


if __name__ == "__main__":
    p, ic = build()
    print("saved:", p, os.path.getsize(p), "|", ic, os.path.getsize(ic))
