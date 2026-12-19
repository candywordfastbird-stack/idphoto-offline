# -*- coding: utf-8 -*-
"""无界面自检：验证核心管线全流程可离线运行（python main.py --selftest）

生成合成人像 → 自动抠图 → 颜色键抠图 → 换底色合成 → 精确尺寸校验
→ JPG 体积控制 → PNG 导出 → DPI 元数据校验
"""

import os
import sys
import numpy as np

OUT_DIR = os.path.join(os.getcwd(), "idphoto_selftest_out")

FAILURES = []


def check(name, cond, detail=""):
    tag = "PASS" if cond else "FAIL"
    print("[%s] %s %s" % (tag, name, detail))
    if not cond:
        FAILURES.append(name)


def make_synthetic_portrait(w=1200, h=1600):
    """合成一张蓝色渐变背景 + 肤色人脸 + 深色躯干的测试照片。"""
    import cv2
    img = np.zeros((h, w, 3), np.uint8)
    for y in range(h):  # 蓝色渐变背景
        t = y / float(h)
        img[y, :, 0] = int(200 + 40 * t)
        img[y, :, 1] = int(130 + 20 * t)
        img[y, :, 2] = int(60 + 10 * t)
    noise = np.random.default_rng(7).normal(0, 3, img.shape).astype(np.int16)
    img = np.clip(img.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    # 躯干（深灰西装）
    cv2.ellipse(img, (w // 2, int(h * 1.08)), (int(w * 0.42), int(h * 0.40)),
                0, 0, 360, (40, 45, 55), -1)
    # 脖子（连接头部与躯干）
    cv2.rectangle(img, (int(w * 0.44), int(h * 0.48)), (int(w * 0.56), int(h * 0.74)),
                  (150, 190, 225), -1)
    # 白衬衫领口
    cv2.rectangle(img, (int(w * 0.46), int(h * 0.66)), (int(w * 0.54), int(h * 0.78)),
                  (235, 235, 235), -1)
    # 头部（肤色椭圆 + 深色头发）
    cv2.ellipse(img, (w // 2, int(h * 0.38)), (int(w * 0.15), int(h * 0.16)),
                0, 0, 360, (150, 190, 225), -1)
    cv2.ellipse(img, (w // 2, int(h * 0.30)), (int(w * 0.15), int(h * 0.075)),
                0, 0, 360, (30, 35, 45), -1)  # 头发
    return img


def run_selftest():
    import idphoto_core as core
    os.makedirs(OUT_DIR, exist_ok=True)

    # 1) 内存合成图直接走管线（不经过文件）
    img = make_synthetic_portrait()
    H, W = img.shape[:2]

    # 2) 自动抠图（可能检测不到人脸 —— 两种路径都必须能出结果）
    alpha, info_auto = core.segment_auto(img)
    check("自动抠图输出尺寸", alpha.shape == (H, W),
          "%s vs (%d,%d)" % (alpha.shape, H, W))
    frac = float((alpha > 127).mean())
    check("自动抠图主体占比合理", 0.03 < frac < 0.97, "ratio=%.2f" % frac)

    # 3) 颜色键抠图（取背景蓝）
    ck = core.sample_corner_color(img)
    alpha2, info_ck = core.segment_colorkey(img, ck, 35)
    frac2 = float((alpha2 > 127).mean())
    check("颜色键抠图主体占比合理", 0.10 < frac2 < 0.90, "ratio=%.2f" % frac2)

    # 4) 人脸定位 + 构图建议（允许失败路径）
    cascade = core._cascade()
    check("人脸检测模型可用（离线内置）", cascade is not None and not cascade.empty())
    import cv2
    face = core.detect_face(cv2.resize(img, (600, 800)))
    crop = core.suggest_crop(img.shape, face, 295.0 / 413.0)
    check("裁剪框在图像范围内",
          0 <= crop[0] and 0 <= crop[1]
          and crop[0] + crop[2] <= W and crop[1] + crop[3] <= H, str(crop))
    check("裁剪框宽高比正确",
          abs(crop[2] / float(crop[3]) - 295.0 / 413.0) < 0.02,
          "%.4f" % (crop[2] / float(crop[3])))

    # 5) 换底色合成：白底 + 精确像素
    out = core.compose(img, alpha2, crop, 295, 413, core.BG_WHITE)
    check("白底合成精确像素", out.shape == (413, 295, 3), str(out.shape))
    corners = [out[2, 2], out[2, -3], out[-3, 2], out[-3, -3]]
    white_ok = all(int(c[0]) > 230 and int(c[1]) > 230 and int(c[2]) > 230 for c in corners)
    check("白底四角为白", white_ok, str([c.tolist() for c in corners]))

    # 6) 红底合成
    out_red = core.compose(img, alpha2, crop, 413, 579, core.BG_RED)
    check("红底合成（二寸）像素", out_red.shape == (579, 413, 3), str(out_red.shape))

    # 6.5) 自动抠图 + 蓝底成品（供人工抽查）
    out_auto = core.compose(img, alpha, crop, 295, 413, core.BG_BLUE)
    core.save_image(out_auto, os.path.join(OUT_DIR, "test_auto_blue.jpg"), 300)

    # 7) JPG 体积控制（目标 <= 120KB）
    jpg_path = os.path.join(OUT_DIR, "test_1inch_white.jpg")
    info = core.save_image(out, jpg_path, dpi=300, quality=92, max_kb=120)
    check("JPG 存在", os.path.isfile(jpg_path))
    kb = os.path.getsize(jpg_path) / 1024.0
    check("JPG 体积 <= 120KB", kb <= 120.5, "%.1fKB (q=%s scaled=%s)"
          % (kb, info["quality"], info["scaled"]))

    # 8) PNG + DPI 元数据
    png_path = os.path.join(OUT_DIR, "test_2inch_red.png")
    core.save_image(out_red, png_path, dpi=300)
    check("PNG 存在", os.path.isfile(png_path))
    from PIL import Image
    with Image.open(png_path) as im2:
        dpi2 = im2.info.get("dpi", (0, 0))
    check("PNG DPI 元数据", abs(dpi2[0] - 300) < 2 and abs(dpi2[1] - 300) < 2, str(dpi2))

    # 9) load_image 错误提示（损坏文件）
    bad = os.path.join(OUT_DIR, "bad.jpg")
    with open(bad, "wb") as f:
        f.write(b"not-an-image")
    try:
        core.load_image(bad)
        check("损坏文件给出明确错误", False, "no exception")
    except core.LoadError:
        check("损坏文件给出明确错误", True)

    # 10) 不抠图模式合成（保留原背景）
    out_raw = core.compose(img, None, crop, 295, 413, core.BG_WHITE)
    check("不抠图模式合成", out_raw.shape == (413, 295, 3), str(out_raw.shape))

    print("-" * 50)
    if FAILURES:
        print("自检失败：%d 项 -> %s" % (len(FAILURES), ", ".join(FAILURES)))
        return 1
    print("全部 15 项自检通过；示例输出目录：%s" % OUT_DIR)
    return 0


if __name__ == "__main__":
    sys.exit(run_selftest())
