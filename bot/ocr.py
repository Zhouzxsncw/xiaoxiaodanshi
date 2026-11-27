import io
import re
import sys
from pathlib import Path

import ddddocr
from PIL import Image, ImageOps


def clean(s):
    return re.sub(r"\D", "", s or "")


def recognize(path):
    with open(path, "rb") as f:
        data = f.read()

    ocr = ddddocr.DdddOcr(show_ad=False)
    results = []

    results.append(clean(ocr.classification(data)))

    try:
        img = Image.open(io.BytesIO(data)).convert("RGB")
        buf = io.BytesIO()
        ImageOps.autocontrast(ImageOps.grayscale(img)).save(buf, format="PNG")
        results.append(clean(ocr.classification(buf.getvalue())))
        buf = io.BytesIO()
        img.resize((img.width * 2, img.height * 2), Image.LANCZOS).save(buf, format="PNG")
        results.append(clean(ocr.classification(buf.getvalue())))
    except Exception:
        pass

    best = next((r for r in results if len(r) == 4), None)
    if best is None:
        best = max(results, key=len, default="")
    return best


def worker_main(argv):
    """打包后在子进程中运行：--ocr-worker <图片> [结果文件]"""
    if not argv:
        return 2
    image = argv[0]
    out_file = argv[1] if len(argv) > 1 else ""
    result = recognize(image)
    if out_file:
        Path(out_file).write_text(result, encoding="utf-8")
    if sys.stdout is not None:
        print(result)
    return 0


def main():
    path = sys.argv[1]
    out_file = sys.argv[2] if len(sys.argv) > 2 else ""
    return worker_main([path, out_file])


if __name__ == "__main__":
    sys.exit(main())
