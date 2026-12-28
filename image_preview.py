"""Generate a bounded vision-only preview; never change project deliverables."""
import sys
import io
from PIL import Image, ImageOps

def preview(raw,edge):
    with Image.open(io.BytesIO(raw)) as im:
        im=ImageOps.exif_transpose(im)
        im.thumbnail((edge,edge),Image.Resampling.LANCZOS)
        if im.mode in ("RGBA","LA") or "transparency" in im.info:
            im=im.convert("RGBA")
        else:im=im.convert("RGB")
        out=io.BytesIO();im.save(out,format="PNG")
        return out.getvalue()

if __name__=="__main__":
    edge=int(sys.argv[1])
    if not 128<=edge<=1024:raise SystemExit("Invalid preview size")
    raw=sys.stdin.buffer.read(12*1024**2+1)
    if len(raw)>12*1024**2:raise SystemExit("Image too large")
    sys.stdout.buffer.write(preview(raw,edge))
