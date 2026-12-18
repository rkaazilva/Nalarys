"""Lightweight Nalarys logo helper (Pillow-only) safe for slim public web deployments."""

import io
from pathlib import Path
from typing import Dict, Optional, Tuple
from PIL import Image

_NALARYS_LOGO_CACHE: Dict[str, Tuple[float, bytes]] = {}


def get_default_nalarys_logo_bytes(
    variant: str = "wordmark",
    max_dim: Tuple[int, int] = (480, 180),
) -> Optional[bytes]:
    """
    Loads the official Nalarys logo from `<repo>/asset/` (`2.png` wordmark or `1.png` mark),
    trims outer transparent margins so it fills headers cleanly without tiny padding,
    and returns normalized PNG bytes. Returns None gracefully if asset is missing.
    """
    fname = "1.png" if str(variant).lower() in ("mark", "icon", "1") else "2.png"
    logo_path = Path(__file__).resolve().parent.parent.parent / "asset" / fname
    if not logo_path.is_file():
        return None
    cache_key = f"{fname}:{max_dim[0]}x{max_dim[1]}"
    try:
        mtime = logo_path.stat().st_mtime
        cached = _NALARYS_LOGO_CACHE.get(cache_key)
        if cached and cached[0] == mtime:
            return cached[1]
        with Image.open(logo_path) as im:
            rgba = im.convert("RGBA") if im.mode != "RGBA" else im.copy()
        bbox = rgba.getbbox()
        if bbox:
            pad_x = max(4, int((bbox[2] - bbox[0]) * 0.03))
            pad_y = max(4, int((bbox[3] - bbox[1]) * 0.04))
            crop_box = (
                max(0, bbox[0] - pad_x),
                max(0, bbox[1] - pad_y),
                min(rgba.width, bbox[2] + pad_x),
                min(rgba.height, bbox[3] + pad_y),
            )
            rgba = rgba.crop(crop_box)
        rgba.thumbnail(max_dim, Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgba.save(buf, format="PNG", optimize=True)
        raw_out = buf.getvalue()
        _NALARYS_LOGO_CACHE[cache_key] = (mtime, raw_out)
        return raw_out
    except Exception:
        return None
