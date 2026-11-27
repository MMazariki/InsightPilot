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


def paste_reference(original, reference, mask, fit="cover", feather=4):
    """The "paste exactly" mode: the reference image fills the box around
    the mask (cover = fill and crop, contain = whole reference, letterboxed
    with the original), visible only inside the mask."""

    original = original.convert("RGB")
    box = mask.getbbox()
    if box is None:
        return original
    size = (box[2] - box[0], box[3] - box[1])
    reference = ImageOps.exif_transpose(reference).convert("RGB")
    if fit == "contain":
        fitted = original.crop(box)
        inner = ImageOps.contain(reference, size, Image.Resampling.LANCZOS)
        fitted.paste(inner, ((size[0] - inner.size[0]) // 2, (size[1] - inner.size[1]) // 2))
    else:
        fitted = ImageOps.fit(reference, size, Image.Resampling.LANCZOS)
    patch = original.copy()
    patch.paste(fitted, box[:2])
    return Image.composite(patch, original, feathered(mask, feather))
