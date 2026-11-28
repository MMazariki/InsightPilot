"""Image and mask geometry shared by the image service and the app.

Only Pillow is needed, so the app (Python 3.15, no PyTorch) and the service
(Python 3.12) both use it. A mask is a grayscale image the size of the
picture: white = change this, black = keep.
"""

from PIL import Image, ImageFilter, ImageOps


def clean_mask(mask, size):
    """The mask as "L" at ``size``, pure black/white."""

    mask = ImageOps.exif_transpose(mask) if hasattr(mask, "getexif") else mask
    if mask.mode in ("RGBA", "LA"):
        mask = mask.getchannel("A")
    mask = mask.convert("L")
    if mask.size != size:
        mask = mask.resize(size, Image.Resampling.NEAREST)
    return mask.point(lambda v: 255 if v >= 128 else 0)


def mask_box(mask, padding=32, min_side=64):
    """The box around the white part, padded, or None when nothing is masked."""

    box = mask.getbbox()
    if box is None:
        return None
    width, height = mask.size
    left, top, right, bottom = box
    # Pad, and grow small selections so the model sees some surroundings.
    grow_x = max(padding, (min_side - (right - left)) // 2 + 1)
    grow_y = max(padding, (min_side - (bottom - top)) // 2 + 1)
    return (max(0, left - grow_x), max(0, top - grow_y),
            min(width, right + grow_x), min(height, bottom + grow_y))


def coverage(mask):
    """Share of the picture that is masked (0..1)."""

    histogram = mask.histogram()
    return sum(histogram[128:]) / max(1, mask.size[0] * mask.size[1])


def work_size(size, max_side, multiple=8):
    """``size`` scaled so the longer side is ``max_side``, both multiples of 8."""

    width, height = size
    scale = max_side / max(width, height)
    return (max(multiple, round(width * scale / multiple) * multiple),
            max(multiple, round(height * scale / multiple) * multiple))


def grow(mask, pixels):
    """The mask widened by ``pixels`` on every side (fast at any size: a box
    blur spreads white exactly that far, then anything touched counts)."""

    if pixels <= 0:
        return mask
    return mask.filter(ImageFilter.BoxBlur(pixels)).point(lambda v: 255 if v > 0 else 0)


def model_mask(mask, feather):
    """The mask the model gets: wider than the blend (``feathered``) reaches.
    Inpainting models leave artefacts right on their mask's edge (a dotted
    line); with this margin that edge never shows in the result. The blend
    reaches about 2x ``feather`` (grow by half, then a Gaussian tail), so
    the margin is 3x; 2x still showed the line faintly at strength 1.0."""

    return grow(mask, 3 * feather) if feather > 0 else mask


def feathered(mask, radius):
    """A soft-edged copy of the mask for blending the result back in: fully
    the new picture inside the selection, fading to the original within
    about ``radius`` pixels outside it (less than ``model_mask``'s margin)."""

    if radius <= 0:
        return mask
    half = max(1, radius // 2)
    return grow(mask, half).filter(ImageFilter.GaussianBlur(half))


def blend_back(original, generated, mask, box, feather):
    """Put ``generated`` (the edited crop) into ``original`` inside the mask.
    Pixels outside the (feathered) mask stay exactly as they were."""

    original = original.convert("RGB")
    crop_size = (box[2] - box[0], box[3] - box[1])
    patch = original.copy()
    patch.paste(generated.convert("RGB").resize(crop_size, Image.Resampling.LANCZOS),
                box[:2])
    return Image.composite(patch, original, feathered(mask, feather))


# Detail matching: how far a pasted picture may be scaled down (and back
# up) to lose detail the base picture does not have.
DETAIL_STEPS = (1.0, 0.85, 0.7, 0.6, 0.5, 0.42, 0.35, 0.3, 0.25, 0.2)


def _detail(image, weight=None):
    """Fine detail relative to medium detail (0..~1): low for soft, blurry
    or upscaled pictures, high for sharp ones. Independent of how much
    contrast the content has. None when there is too little texture to
    tell (a plain wall)."""

    import numpy as np

    gray = image.convert("L")
    g = np.asarray(gray, dtype=np.float32)
    fine = np.abs(g - np.asarray(gray.filter(ImageFilter.GaussianBlur(1)), np.float32))
    mid = np.abs(g - np.asarray(gray.filter(ImageFilter.GaussianBlur(4)), np.float32))
    w = np.ones_like(g) if weight is None else weight
    if w.sum() < 64:
        return None
    mid_mean = float((mid * w).sum() / w.sum())
    if mid_mean < 1.5:
        return None
    return float((fine * w).sum() / w.sum()) / mid_mean


def soften(image, factor):
    """``image`` with only the detail it would keep at ``factor`` of its
    size: scaled down, then back up."""

    if factor >= 1:
        return image
    small = (max(1, round(image.width * factor)), max(1, round(image.height * factor)))
    return image.resize(small, Image.Resampling.LANCZOS).resize(
        image.size, Image.Resampling.BICUBIC)


def match_detail(patch, original, mask, box, ring=24):
    """Soften ``patch`` (the picture going into ``box``) until it is no
    sharper than ``original`` just around the mask. Returns
    ``(patch, factor)``; factor 1.0 = unchanged (or not measurable)."""

    import numpy as np

    width, height = original.size
    outer = (max(0, box[0] - ring), max(0, box[1] - ring),
             min(width, box[2] + ring), min(height, box[3] + ring))
    around = original.crop(outer)
    outside = (np.asarray(mask.crop(outer).convert("L")) < 128).astype(np.float32)
    target = _detail(around, outside)
    if target is None:
        return patch, 1.0
    for factor in DETAIL_STEPS:
        softened = soften(patch, factor)
        found = _detail(softened)
        if found is None or found <= target * 1.05:
            return softened, factor
    return softened, DETAIL_STEPS[-1]


def paste_reference(original, reference, mask, fit="cover", feather=4, match=False,
                    info=None):
    """The "paste exactly" mode: the reference image fills the box around
    the mask (cover = fill and crop, contain = whole reference, letterboxed
    with the original), visible only inside the mask. With ``match``, it is
    softened to the base picture's level of detail (``match_detail``; the
    factor goes into ``info["detail"]``) so a sharper, higher-resolution
    picture does not stand out."""

    original = original.convert("RGB")
    box = mask.getbbox()
    if box is None:
        return original
    size = (box[2] - box[0], box[3] - box[1])
    reference = ImageOps.exif_transpose(reference).convert("RGB")
    if fit == "contain":
        fitted = original.crop(box)
        inner = ImageOps.contain(reference, size, Image.Resampling.LANCZOS)
        factor = 1.0
        if match:
            inner, factor = match_detail(inner, original, mask, box)
        fitted.paste(inner, ((size[0] - inner.size[0]) // 2, (size[1] - inner.size[1]) // 2))
    else:
        fitted = ImageOps.fit(reference, size, Image.Resampling.LANCZOS)
        factor = 1.0
        if match:
            fitted, factor = match_detail(fitted, original, mask, box)
    if info is not None:
        info["detail"] = factor
    patch = original.copy()
    patch.paste(fitted, box[:2])
    return Image.composite(patch, original, feathered(mask, feather))


def fill_hole(image, mask):
    """The masked area filled smoothly from the colours around it (a
    push-pull fill: known pixels are averaged down a pyramid, then spread
    back up into the hole). No model, so nothing is invented; the result is
    blurry inside the hole, a neutral start for a model to add texture to."""

    import numpy as np

    pixels = np.asarray(image.convert("RGB"), dtype=np.float32)
    known = (np.asarray(mask.convert("L")) < 128).astype(np.float32)
    if known.all() or not known.any():
        return image.convert("RGB")
    return Image.fromarray(np.clip(_push_pull(pixels, known), 0, 255).astype(np.uint8))


def _push_pull(pixels, known):
    import numpy as np

    height, width = known.shape
    if known.all() or min(height, width) <= 2:
        if known.any() and not known.all():
            mean = (pixels * known[..., None]).sum((0, 1)) / known.sum()
            pixels = np.where(known[..., None] > 0, pixels, mean)
        return pixels
    # Down: 2x2 weighted averages of the known pixels (pad to even sizes).
    ph, pw = height + height % 2, width + width % 2
    weighted = np.zeros((ph, pw, 3), np.float32)
    weights = np.zeros((ph, pw), np.float32)
    weighted[:height, :width] = pixels * known[..., None]
    weights[:height, :width] = known
    total = weighted.reshape(ph // 2, 2, pw // 2, 2, 3).sum((1, 3))
    count = weights.reshape(ph // 2, 2, pw // 2, 2).sum((1, 3))
    small = total / np.maximum(count, 1e-6)[..., None]
    small = _push_pull(small, (count > 0).astype(np.float32))
    # Up: smooth enlargement, used only where nothing was known.
    up = Image.fromarray(np.clip(small, 0, 255).astype(np.uint8)).resize(
        (pw, ph), Image.Resampling.BILINEAR)
    up = np.asarray(up, dtype=np.float32)[:height, :width]
    return np.where(known[..., None] > 0, pixels, up)
