# -*- coding: utf-8 -*-
"""
离线证件照制作工具 —— 核心图像处理管线（纯本地，无任何网络调用）

功能：
  - 图片导入（含 EXIF 方向自动纠正）
  - 人像抠图：GrabCut 自动模式 / 颜色键（取色+容差）模式
  - 证件照构图：人脸自动定位 + 等比裁剪（绝不拉伸变形）
  - 底色合成：白/蓝/红/自定义
  - 导出 JPG（画质与目标文件大小控制）/ PNG（写入 DPI 元数据）
"""

import os
import numpy as np
import cv2
from PIL import Image, ImageOps

# ---------------------------------------------------------------- 常量

MAX_LOAD_SIDE = 6000      # 导入图片最大边长，超过则等比缩小
MIN_LOAD_SIDE = 80        # 小于该值视为无法处理
MAX_SEG_SIDE = 800        # 抠图计算用降采样边长（结果再放大回原图尺寸）

# 常用证件照规格：名称, 宽mm, 高mm, 像素宽, 像素高, DPI
PRESETS = [
    ("一寸 (25×35mm)",        25, 35, 295, 413, 300),
    ("小一寸 (22×32mm)",      22, 32, 260, 378, 300),
    ("大一寸 (33×48mm)",      33, 48, 390, 567, 300),
    ("二寸 (35×49mm)",        35, 49, 413, 579, 300),
    ("小二寸 (35×45mm)",      35, 45, 413, 531, 300),
    ("二代身份证 (26×32mm)",  26, 32, 358, 441, 350),
    ("社保卡 (26×32mm)",      26, 32, 358, 441, 350),
    ("驾驶证 (22×32mm)",      22, 32, 260, 378, 300),
    ("护照/通行证 (33×48mm)", 33, 48, 390, 567, 300),
    ("美国签证 (51×51mm)",    51, 51, 600, 600, 300),
]

# 常用底色（RGB）
BG_WHITE = (255, 255, 255)
BG_BLUE  = (67, 142, 219)    # #438EDB 标准蓝底
BG_RED   = (255, 0, 0)       # 大红底

SEG_AUTO = "auto"
SEG_COLORKEY = "colorkey"
SEG_NONE = "none"


class LoadError(Exception):
    """图片导入失败（原因已转成用户可读的中文提示）"""
    pass


# ---------------------------------------------------------------- 级联人脸检测器

_CASCADE = None


def _cascade():
    global _CASCADE
    if _CASCADE is None:
        names = ("haarcascade_frontalface_alt2.xml", "haarcascade_frontalface_default.xml")
        c = None
        base = getattr(cv2.data, "haarcascades", None) if hasattr(cv2, "data") else None
        if base:
            for n in names:
                p = os.path.join(base, n)
                if os.path.isfile(p):
                    c = cv2.CascadeClassifier(p)
                    if not c.empty():
                        break
                    c = None
        _CASCADE = c
    return _CASCADE


# ---------------------------------------------------------------- 导入

def load_image(path):
    """读取图片为 BGR ndarray。失败抛 LoadError（中文提示）。"""
    if not os.path.isfile(path):
        raise LoadError("找不到文件：%s" % path)
    try:
        im = Image.open(path)
        im = ImageOps.exif_transpose(im)   # 手机照片方向自动纠正
        im = im.convert("RGB")
    except Exception:
        raise LoadError("无法解析该图片：文件可能已损坏，或格式不受支持（支持 JPG/PNG/BMP/WEBP/TIFF）")
    w, h = im.size
    if w < MIN_LOAD_SIDE or h < MIN_LOAD_SIDE:
        raise LoadError("图片太小（%d×%d 像素），无法生成证件照，请更换更大尺寸的照片" % (w, h))
    notes = []
    if max(w, h) > MAX_LOAD_SIDE:
        s = MAX_LOAD_SIDE / max(w, h)
        im = im.resize((int(w * s), int(h * s)), Image.LANCZOS)
        notes.append("原图较大，已自动缩小到 %d×%d 以便处理" % im.size)
    arr = np.asarray(im, dtype=np.uint8)[:, :, ::-1].copy()  # RGB -> BGR
    return arr, notes


# ---------------------------------------------------------------- 人脸检测与构图建议

def detect_face(bgr):
    """返回最大人脸 (x, y, w, h)，找不到返回 None。"""
    c = _cascade()
    if c is None or c.empty():
        return None
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    gray = cv2.equalizeHist(gray)
    h, w = gray.shape
    min_side = max(36, min(w, h) // 12)
    faces = c.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5,
                               minSize=(min_side, min_side))
    if faces is None or len(faces) == 0:
        return None
    x, y, fw, fh = sorted(faces, key=lambda f: int(f[2]) * int(f[3]), reverse=True)[0]
    return (int(x), int(y), int(fw), int(fh))


def suggest_crop(shape, face, aspect):
    """
    依据人脸框给出证件照裁剪框（等比，宽/高 = aspect）。
    经验参数：人脸框顶部落在裁剪框高度 23% 处，人脸框高约占 42%。
    无脸时退回默认构图（画面上方居中）。
    """
    H, W = shape[:2]
    if face is not None:
        fx, fy, fw, fh = face
        crop_h = fh / 0.42
        crop_w = crop_h * aspect
        x = fx + fw / 2.0 - crop_w / 2.0
        y = fy - 0.23 * crop_h
    else:
        crop_h = H * 0.82
        crop_w = crop_h * aspect
        x = W / 2.0 - crop_w / 2.0
        y = H * 0.05
    return clamp_rect(x, y, crop_w, crop_h, W, H)


def clamp_rect(x, y, w, h, W, H):
    """把矩形约束进图像范围：先等比缩小到能放下，再平移进边界。"""
    w = max(20.0, min(float(w), float(W)))
    h = max(20.0, min(float(h), float(H)))
    # 保持宽高比的前提下允许少许不匹配的收敛（外部保证 aspect，这里只做夹紧）
    s = min(1.0, float(W) / w, float(H) / h)
    if s < 1.0:
        w, h = w * s, h * s
    x = min(max(0.0, x), W - w)
    y = min(max(0.0, y), H - h)
    return (int(round(x)), int(round(y)), int(round(w)), int(round(h)))


# ---------------------------------------------------------------- 抠图

def _mask_cleanup(mask, keep_hint=None):
    """形态学清理 + 保留主体连通域 + 填补内部孔洞。mask: 0/255 uint8"""
    k = max(3, (int(min(mask.shape[:2]) * 0.010) | 1))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE,
                            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    k2 = max(3, (k // 2) | 1)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN,
                            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k2, k2)))

    # 只保留一个主体连通域：优先取包含 hint 点的域，否则取面积最大的
    n, labels = cv2.connectedComponents(mask)
    if n > 2:
        chosen = 0
        if keep_hint is not None:
            hx, hy = int(keep_hint[0]), int(keep_hint[1])
            if 0 <= hx < labels.shape[1] and 0 <= hy < labels.shape[0]:
                lab = labels[hy, hx]
                if lab != 0:
                    chosen = int(lab)
        if chosen == 0:
            areas = [(int((labels == i).sum()), i) for i in range(1, n)]
            chosen = max(areas)[1]
        mask = np.where(labels == chosen, 255, 0).astype(np.uint8)

    # 填补孔洞：只把不与边界连通的背景区域并入前景
    inv = (mask == 0).astype(np.uint8)
    n2, lab2 = cv2.connectedComponents(inv)
    border = np.zeros(n2, dtype=bool)
    for arr in (lab2[0, :], lab2[-1, :], lab2[:, 0], lab2[:, -1]):
        border[np.unique(arr)] = True
    border[0] = True
    holes = ~border[lab2]
    mask[holes] = 255
    return mask


def _feather_alpha(mask_small, target_wh, feather=True):
    """把小尺寸掩膜放大回原图尺寸并做边缘羽化。"""
    a = cv2.resize(mask_small, target_wh, interpolation=cv2.INTER_LINEAR)
    if feather:
        side = min(target_wh)
        er = max(1, int(side / 500))
        if er >= 1:
            a = cv2.erode(a, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (er * 2 + 1,) * 2))
        a = cv2.GaussianBlur(a, (0, 0), sigmaX=max(1.0, side * 0.0035),
                             sigmaY=max(1.0, side * 0.0035))
    return a


def segment_auto(orig_bgr):
    """
    GrabCut 自动抠图（掩膜初始化版）：
      - 人脸定位后给出「可能前景」矩形（脸 + 躯干区域）
      - 外圈边界带里与上方背景参考色接近的像素 → 确定背景
      - 脸部中心 + 躯干中轴 → 确定前景种子（防止肩部被误切）
      - GrabCut 迭代分割 → 形态学清理 → 最大连通域 → 填洞 → 羽化
    返回 (alpha uint8 原图尺寸, info dict)。
    """
    H, W = orig_bgr.shape[:2]
    s = min(1.0, MAX_SEG_SIDE / float(max(W, H)))
    seg = cv2.resize(orig_bgr, (int(W * s), int(H * s)),
                     interpolation=cv2.INTER_AREA) if s < 1.0 else orig_bgr
    sh, sw = seg.shape[:2]
    face = detect_face(seg)

    # 背景参考色：取上方两角小块的中位色（人像照上角通常是背景）
    r = max(6, min(sh, sw) // 24)
    top = np.concatenate([seg[:r, :r].reshape(-1, 3), seg[:r, -r:].reshape(-1, 3)], axis=0)
    bg_ref = np.median(top, axis=0).astype(np.uint8)

    if face is not None:
        fx, fy, fw, fh = face
        x0 = max(0, int(fx - 2.0 * fw))
        x1 = min(sw, int(fx + 3.0 * fw))
        y0 = max(0, int(fy - 1.1 * fh))
        y1 = sh
    else:
        x0, y0, x1, y1 = int(sw * 0.06), int(sh * 0.03), int(sw * 0.94), sh
    if (x1 - x0) * (y1 - y0) / float(sw * sh) > 0.88:
        # 人脸特别大（特写）时矩形退化成整图，改用四周留边的默认矩形
        x0, y0, x1, y1 = int(sw * 0.04), int(sh * 0.02), int(sw * 0.96), sh

    mask = np.zeros((sh, sw), np.uint8)
    mask[y0:y1, x0:x1] = cv2.GC_PR_FGD

    # 外圈边界带里与背景参考色接近的像素 → 确定背景（只限边界带，避免误伤脸部高光）
    lab = cv2.cvtColor(seg, cv2.COLOR_BGR2LAB).astype(np.float32)
    ref = cv2.cvtColor(np.uint8([[[int(bg_ref[0]), int(bg_ref[1]), int(bg_ref[2])]]]),
                       cv2.COLOR_BGR2LAB)[0, 0].astype(np.float32)
    dist = np.sqrt(((lab - ref[None, None, :]) ** 2).sum(axis=2))
    ring = np.zeros((sh, sw), bool)
    bt = max(2, int(sh * 0.02))
    bh = max(4, int(sh * 0.07))
    bl = max(2, int(sw * 0.03))
    ring[:bt, :] = True
    ring[sh - bh:, :] = True
    ring[:, :bl] = True
    ring[:, -bl:] = True
    mask[ring & (dist < 30)] = cv2.GC_BGD

    # 前景种子：脸中心椭圆 + 躯干中轴
    if face is not None:
        cv2.ellipse(mask, (int(fx + fw / 2.0), int(fy + fh * 0.55)),
                    (int(fw * 0.30), int(fh * 0.38)), 0, 0, 360, cv2.GC_FGD, -1)
        cv2.rectangle(mask, (int(fx + fw * 0.22), int(fy + fh)),
                      (int(fx + fw * 0.78), sh - 1), cv2.GC_FGD, -1)
        hint = (int(fx + fw / 2.0), min(sh - 1, int(fy + fh * 1.8)))
    else:
        cv2.ellipse(mask, (sw // 2, int(sh * 0.5)), (int(sw * 0.18), int(sh * 0.25)),
                    0, 0, 360, cv2.GC_FGD, -1)
        cv2.rectangle(mask, (int(sw * 0.40), int(sh * 0.55)),
                      (int(sw * 0.60), sh - 1), cv2.GC_FGD, -1)
        hint = (sw // 2, int(sh * 0.6))

    bgd = np.zeros((1, 65), np.float64)
    fgd = np.zeros((1, 65), np.float64)
    ok = False
    try:
        cv2.grabCut(seg, mask, None, bgd, fgd, 4, cv2.GC_INIT_WITH_MASK)
        ok = True
    except cv2.error:
        ok = False
    if ok:
        m = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
    else:
        m = np.zeros((sh, sw), np.uint8)
        m[y0:y1, x0:x1] = 255

    m = _mask_cleanup(m, keep_hint=hint)
    alpha = _feather_alpha(m, (W, H))
    ratio = float((alpha > 127).mean())
    return alpha, {"face_found": face is not None,
                   "grabcut_ok": ok,
                   "subject_ratio": round(ratio, 3),
                   "low_confidence": (ratio > 0.985 or ratio < 0.02)}


def segment_colorkey(orig_bgr, bgr_color, tolerance):
    """
    颜色键抠图：与取色相近、且与画面边缘连通的区域判为背景。
    tolerance: 0-100（滑杆值）
    返回 (alpha 原图尺寸, info dict)
    """
    H, W = orig_bgr.shape[:2]
    t = 8.0 + float(tolerance) * 1.2   # Lab 距离阈值
    lab = cv2.cvtColor(orig_bgr, cv2.COLOR_BGR2LAB).astype(np.int16)
    ref = cv2.cvtColor(np.uint8([[[int(bgr_color[0]), int(bgr_color[1]), int(bgr_color[2])]]]),
                       cv2.COLOR_BGR2LAB)[0, 0].astype(np.int16)
    dist = np.sqrt(((lab - ref[None, None, :]) ** 2).sum(axis=2))
    bg = (dist <= t).astype(np.uint8)

    # 背景必须与图片边缘连通，避免误删与背景同色的衣服
    n, lab2 = cv2.connectedComponents(bg)
    border = np.zeros(n, dtype=bool)
    for arr in (lab2[0, :], lab2[-1, :], lab2[:, 0], lab2[:, -1]):
        border[np.unique(arr)] = True
    border[0] = True
    bg2 = border[lab2] & (lab2 != 0)

    m = np.where(bg2, 0, 255).astype(np.uint8)
    m = _mask_cleanup(m, keep_hint=None)
    alpha = _feather_alpha(m, (W, H))
    return alpha, {"subject_ratio": round(float((alpha > 127).mean()), 3)}


def sample_corner_color(orig_bgr):
    """取四角小块的中位色作为颜色键的默认取色（适合纯色影棚背景）。"""
    h, w = orig_bgr.shape[:2]
    r = max(6, min(h, w) // 24)
    patches = [orig_bgr[:r, :r], orig_bgr[:r, -r:],
               orig_bgr[-r:, :r], orig_bgr[-r:, -r:]]
    pts = np.concatenate([p.reshape(-1, 3) for p in patches], axis=0)
    med = np.median(pts, axis=0).astype(np.uint8)
    return (int(med[0]), int(med[1]), int(med[2]))  # BGR


# ---------------------------------------------------------------- 裁剪与合成

def compose(orig_bgr, alpha, crop, px_w, px_h, bg_rgb):
    """
    等比裁剪 + 合成底色。crop=(x,y,w,h)，宽高比必须等于 px_w/px_h。
    alpha 为 None 时直接使用原像素（不抠图模式）。
    """
    x, y, w, h = [int(round(v)) for v in crop]
    x = max(0, min(x, orig_bgr.shape[1] - 1))
    y = max(0, min(y, orig_bgr.shape[0] - 1))
    w = max(1, min(w, orig_bgr.shape[1] - x))
    h = max(1, min(h, orig_bgr.shape[0] - y))
    sub = orig_bgr[y:y + h, x:x + w]
    interp = cv2.INTER_AREA if w >= px_w else cv2.INTER_CUBIC
    sub_r = cv2.resize(sub, (px_w, px_h), interpolation=interp)
    if alpha is not None:
        a = alpha[y:y + h, x:x + w]
        a_r = cv2.resize(a, (px_w, px_h), interpolation=interp).astype(np.float32) / 255.0
        bg = np.empty_like(sub_r)
        bg[:, :] = np.array(bg_rgb[::-1], dtype=np.uint8)  # RGB -> BGR
        out = (sub_r.astype(np.float32) * a_r[..., None]
               + bg.astype(np.float32) * (1.0 - a_r[..., None])).astype(np.uint8)
    else:
        out = sub_r
    return out


# ---------------------------------------------------------------- 导出

def _fit_jpeg_bytes(img_pil, start_quality, max_kb):
    """二分搜索 JPEG 质量 + 必要时等比缩图，使文件 <= max_kb。"""
    import io
    limit = int(max_kb * 1024)
    lo, hi = 30, max(31, int(start_quality))
    best = None
    img = img_pil
    for attempt in range(6):
        while lo <= hi:
            mid = (lo + hi) // 2
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=mid, optimize=True)
            data = buf.getvalue()
            if len(data) <= limit:
                best = (data, mid, img.size)
                lo = mid + 1
            else:
                hi = mid - 1
        if best is not None:
            return best[0], best[1], best[2], (img.size != img_pil.size)
        # 全部超限 → 等比缩小 15% 再试
        w, h = img.size
        img = img.resize((max(1, int(w * 0.85)), max(1, int(h * 0.85))), Image.LANCZOS)
        lo, hi = 30, max(31, int(start_quality))
    return None, 0, img.size, True


def save_image(out_bgr, path, dpi, quality=92, max_kb=None):
    """
    保存成品。JPG 支持画质与最大文件体积控制；PNG 保存原始像素并写入 DPI。
    返回 info dict：{bytes, quality, scaled, warning}
    """
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    img = Image.fromarray(out_bgr[:, :, ::-1])  # BGR -> RGB
    ext = os.path.splitext(path)[1].lower()
    info = {"bytes": 0, "quality": None, "scaled": False, "warning": ""}
    if ext in (".jpg", ".jpeg"):
        if max_kb is not None and max_kb > 0:
            data, q, _, scaled = _fit_jpeg_bytes(img, quality, max_kb)
            if data is None:
                # 极端情况兜底：直接以最低画质保存，并提示
                img.save(path, format="JPEG", quality=30, optimize=True, dpi=(dpi, dpi))
                info.update(bytes=os.path.getsize(path), quality=30, scaled=True,
                            warning="无法压到 %dKB 以内，已按最低画质保存" % int(max_kb))
            else:
                with open(path, "wb") as f:
                    f.write(data)
                info.update(bytes=len(data), quality=q, scaled=scaled)
        else:
            img.save(path, format="JPEG", quality=int(quality), optimize=True, dpi=(dpi, dpi))
            info.update(bytes=os.path.getsize(path), quality=int(quality))
    elif ext == ".png":
        img.save(path, format="PNG", dpi=(dpi, dpi))
        info.update(bytes=os.path.getsize(path))
        if max_kb is not None and max_kb > 0 and info["bytes"] > max_kb * 1024:
            info["warning"] = "PNG 体积 %dKB 超过目标 %dKB，如需精确控大小请改用 JPG" % (
                info["bytes"] // 1024, int(max_kb))
    else:
        raise LoadError("仅支持导出 JPG / PNG 格式")
    return info
