# -*- coding: utf-8 -*-
"""离线证件照制作工具 —— 程序入口

用法：
  python main.py              启动图形界面
  python main.py --selftest   无界面自检（生成示例，验证核心管线与导出）
"""

import sys
import os


def main():
    if "--selftest" in sys.argv:
        import idphoto_selftest
        sys.exit(idphoto_selftest.run_selftest())
    import idphoto_gui
    img = None
    for a in sys.argv[1:]:
        if not a.startswith("-") and os.path.isfile(a):
            img = a
            break
    idphoto_gui.launch(img)


if __name__ == "__main__":
    main()
