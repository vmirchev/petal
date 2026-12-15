"""Vision classifier and transforms from Notebook 03."""
from functools import partial
from math import floor
import random

import numpy as np
import torch
from PIL import Image, ImageOps
from torch import nn
from torchvision import transforms

from app.preprocessing import normalize_pixels

PLANTNET_VITS = "PlantNet/plantnet-300k-v2-vits"


class VisionClassifier(nn.Module):
    def __init__(self, encoder, num_classes, freeze, architecture):
        super().__init__()
        self.encoder = encoder
        self.frozen = freeze
        self.architecture = architecture
        if architecture == "tinynext":
            hidden = encoder.num_features
        elif architecture == "dinov3":
            if encoder.config.model_type != "dinov3_vit":
                raise ValueError("The DINOv3 classifier requires a DINOv3 ViT checkpoint")
            hidden = encoder.config.hidden_size
        else:
            config = encoder.config
            hidden = getattr(config, "projection_dim", None) or config.vision_config.hidden_size
        self.classifier = nn.Sequential(nn.LayerNorm(hidden), nn.Dropout(0.2), nn.Linear(hidden, num_classes))
        self.encoder.requires_grad_(not freeze)

    def forward(self, pixel_values):
        if self.frozen:
            with torch.no_grad():
                embeddings = self.features(pixel_values)
        else:
            embeddings = self.features(pixel_values)
        return self.classifier(embeddings.float())

    def features(self, pixels):
        if self.architecture == "tinynext":
            return self.encoder(pixels)
        if self.architecture == "dinov3":
            return self.encoder(pixel_values=pixels, return_dict=True).pooler_output
        result = self.encoder.get_image_features(pixel_values=pixels)
        if torch.is_tensor(result):
            return result
        for field in ("image_embeds", "pooler_output"):
            value = getattr(result, field, None)
            if torch.is_tensor(value):
                return value
        return result.last_hidden_state[:, 0]

    @property
    def saved_module(self):
        return self.classifier if self.frozen else self


def build_model(config, device="cpu"):
    model = config.model
    if model.architecture == "tinynext":
        import timm

        model_id = f"hf-hub:{model.pretrained_id}"
        if model.revision:
            model_id = f"{model_id}@{model.revision}"
        encoder = timm.create_model(model_id, pretrained=True, num_classes=0, exportable=True)
    elif model.pretrained_id == PLANTNET_VITS:
        encoder = load_plantnet_encoder(model.revision)
    else:
        from transformers import AutoModel

        encoder = AutoModel.from_pretrained(model.pretrained_id, revision=model.revision)
    return VisionClassifier(encoder, model.num_classes, model.freeze_backbone, model.architecture).to(device)


def load_plantnet_encoder(revision):
    from huggingface_hub import hf_hub_download
    from transformers import DINOv3ViTConfig, DINOv3ViTModel

    path = hf_hub_download(PLANTNET_VITS, filename="model.pth", revision=revision)
    checkpoint = torch.load(path, map_location="cpu", weights_only=True)
    if "encoder" in checkpoint:
        weights = checkpoint["encoder"]
    else:
        combined = checkpoint.get("model", checkpoint)
        weights = {name.removeprefix("encoder."): value for name, value in combined.items()
                   if name.startswith("encoder.")}
    # The ViT-S/16 uses the Transformers defaults with four register tokens.
    encoder = DINOv3ViTModel(DINOv3ViTConfig(num_register_tokens=4))
    # Pl@ntNet stores the transformer blocks under model.layer. Transformers 4.57 uses layer.
    compatible_weights = {}
    for name, value in weights.items():
        target = name.removeprefix("model.") if name.startswith("model.layer.") else name
        if target in compatible_weights:
            raise ValueError(f"Pl@ntNet checkpoint contains duplicate encoder weight {target}")
        compatible_weights[target] = value
    encoder.load_state_dict(compatible_weights, strict=True)
    return encoder


def preprocessing(config, *, encoder=None):
    model = config.model
    preprocess = {
        "input_size": [3, 224, 224],
        "color_space": "RGB", "resize_short_side": 255,
        "train_augmentation": {
            "resize_shorter_side": 255,
            "random_resized_crop": {"size": 224, "scale": [0.08, 1.0], "ratio": [0.75, 4 / 3]},
            "random_horizontal_flip_probability": 0.5,
            "evaluation_crop": "center_crop",
        },
    }
    if model.architecture == "tinynext":
        from timm.data import resolve_model_data_config

        recipe = resolve_model_data_config(encoder)
        if tuple(recipe["input_size"]) != (3, 224, 224) or recipe.get("crop_mode", "center") != "center":
            raise ValueError("TinyNeXt preprocessing requires 224×224 RGB inputs with a center crop")
        short_side = floor(224 / recipe["crop_pct"])
        interpolation = recipe["interpolation"]
        preprocess.update(
            mean=list(recipe["mean"]), std=list(recipe["std"]), resize_short_side=short_side,
            evaluation_resize={"size": short_side, "interpolation": interpolation},
        )
        preprocess["train_augmentation"].update(resize_shorter_side=short_side, interpolation=interpolation)
    elif model.pretrained_id == PLANTNET_VITS:
        preprocess.update(
            mean=[0.4425, 0.4695, 0.3266],
            std=[0.2353, 0.2219, 0.2325],
            evaluation_resize={"size": [224, 224], "interpolation": "bicubic"},
        )
    else:
        from transformers import AutoImageProcessor

        processor = AutoImageProcessor.from_pretrained(model.pretrained_id, revision=model.revision)
        preprocess.update(mean=list(processor.image_mean), std=list(processor.image_std))
    return preprocess


def image_tensor(image, *, preprocess):
    return torch.from_numpy(normalize_pixels(image, preprocess))


def transform(preprocess, *, train=False):
    _, size, _ = preprocess["input_size"]
    resize = preprocess.get("evaluation_resize") if not train else None
    if resize:
        interpolation = transforms.InterpolationMode(resize["interpolation"])
        operations = [transforms.Resize(resize["size"], interpolation=interpolation)]
    else:
        training_resize = preprocess.get("train_augmentation", {}).get("interpolation", "bilinear")
        interpolation = transforms.InterpolationMode(training_resize if train else "bilinear")
        operations = [transforms.Resize(preprocess["resize_short_side"], interpolation=interpolation)]
    if train:
        operations.extend([transforms.RandomResizedCrop(size, interpolation=interpolation),
                           transforms.RandomHorizontalFlip()])
    else:
        operations.append(transforms.CenterCrop(size))
    return transforms.Compose([*operations, partial(image_tensor, preprocess=preprocess)])


class Images:
    def __init__(self, rows, apply, *, exif=False):
        self.rows = rows
        self.apply = apply
        self.exif = exif

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, index):
        path, target = self.rows[index]
        with Image.open(path) as image:
            image = ImageOps.exif_transpose(image) if self.exif else image
            return self.apply(image.convert("RGB")), target


def seed_everything(seed):
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)
    torch.backends.cudnn.deterministic = True
    torch.backends.cudnn.benchmark = False
