"""Production image preprocessing for PyTorch and ONNX parity checks."""

import numpy as np
from PIL import Image, ImageOps


def preprocess_image(image, preprocessing):
    """Match the exported evaluation resize, center crop, and normalization."""
    image = ImageOps.exif_transpose(image).convert("RGB")
    _, height, width = preprocessing["input_size"]
    resize = preprocessing.get("evaluation_resize")
    if resize:
        size = resize["size"]
        interpolation = Image.Resampling[resize["interpolation"].upper()]
    else:
        size = int(preprocessing.get("resize_short_side", int(height * 1.14)))
        interpolation = Image.Resampling.BILINEAR
    if isinstance(size, int):
        image_width, image_height = image.size
        short = min(image_width, image_height)
        resize_width = size * image_width // short
        resize_height = size * image_height // short
    else:
        resize_height, resize_width = size
    resized = image.resize((resize_width, resize_height), interpolation)
    left = round((resized.width - width) / 2)
    top = round((resized.height - height) / 2)
    cropped = resized.crop((left, top, left + width, top + height))
    return normalize_pixels(cropped, preprocessing)[None, ...]


def normalize_pixels(image, preprocessing):
    array = np.asarray(image, dtype=np.float32).transpose(2, 0, 1) / 255.0
    mean = np.asarray(preprocessing["mean"], dtype=np.float32).reshape(3, 1, 1)
    std = np.asarray(preprocessing["std"], dtype=np.float32).reshape(3, 1, 1)
    return (array - mean) / std
