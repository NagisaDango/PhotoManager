"""Local instance segmentation and interactive masks. Called on a single worker."""

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from photomanager.storage.paths import model_dir

MATTE = "hustvl/vitmatte-small-composition-1k"
TINY = "facebook/sam2.1-hiera-tiny"


def sam3_path():
    local = model_dir().parent / "sam3"
    if (local / "model.safetensors").exists() or (local / "model.safetensors.index.json").exists():
        return str(local)
    from huggingface_hub import try_to_load_from_cache

    for file in ("model.safetensors", "model.safetensors.index.json"):
        path = try_to_load_from_cache("facebook/sam3", file)
        if isinstance(path, str):
            return str(Path(path).parent)


@lru_cache(maxsize=3)
def load(kind, repo):
    import torch
    import transformers as hf

    device = "cuda" if torch.cuda.is_available() else "cpu"
    if kind == "detect" and not repo:
        from torchvision.models.detection import maskrcnn_resnet50_fpn_v2

        model = maskrcnn_resnet50_fpn_v2(weights="DEFAULT", progress=False, box_score_thresh=0.0)
        return model.eval().to(device), None
    model, processor = {
        "detect": (hf.Sam3Model, hf.Sam3Processor),
        "points": (hf.Sam3TrackerModel, hf.Sam3TrackerProcessor)
        if repo != TINY
        else (hf.Sam2Model, hf.Sam2Processor),
        "matte": (hf.VitMatteForImageMatting, hf.VitMatteImageProcessor),
    }[kind]
    from huggingface_hub import try_to_load_from_cache

    if repo in (MATTE, TINY):
        cached = try_to_load_from_cache(repo, "model.safetensors")
        if isinstance(cached, str) and (Path(cached).parent / "preprocessor_config.json").exists():
            repo = str(Path(cached).parent)
    return model.from_pretrained(repo).eval().to(device), processor.from_pretrained(repo)


def detect(image):
    import torch

    repo = sam3_path()
    model, processor = load("detect", repo)
    with torch.inference_mode():
        if processor is None:
            from torchvision.transforms.functional import to_tensor

            result = model([to_tensor(image).to(next(model.parameters()).device)])[0]
            keep = result["labels"] == 1
            return "maskrcnn_resnet50_fpn_v2:COCO_V1", masks(
                result["masks"][keep, 0] > 0.5, result["scores"][keep]
            )
        inputs = processor(images=image, text="person", return_tensors="pt").to(model.device)
        result = processor.post_process_instance_segmentation(
            model(**inputs),
            threshold=0.0,
            target_sizes=[image.size[::-1]],
        )[0]
        return "facebook/sam3:person", masks(result["masks"], result["scores"])


def masks(values, scores):
    return [
        (Image.fromarray(mask.astype(np.uint8) * 255), score)
        for mask, score in zip(values.cpu().numpy(), scores.tolist())
        if mask.any()
    ]


@lru_cache(maxsize=1)
def embeddings(repo, key, image_bytes, size):
    model, processor = load("points", repo)
    image = Image.frombytes("RGB", size, image_bytes)
    inputs = processor(images=image, return_tensors="pt").to(model.device)
    return model.get_image_embeddings(inputs.pixel_values)


def segment(image, key, prompts, box):
    import torch

    repo = sam3_path() or TINY
    model, processor = load("points", repo)
    options = {}
    if prompts:
        options["input_points"] = [[[p[:2] for p in prompts]]]
        options["input_labels"] = [[[int(p[2]) for p in prompts]]]
    if box:
        options["input_boxes"] = [[box]]
    with torch.inference_mode():
        features = embeddings(repo, key, image.tobytes(), image.size)
        inputs = processor(original_sizes=[image.size[::-1]], return_tensors="pt", **options)
        sizes = inputs.pop("original_sizes")
        output = model(image_embeddings=features, **inputs.to(model.device), multimask_output=False)
        mask = processor.post_process_masks(output.pred_masks.cpu(), sizes)[0][0, 0]
        if not mask.any():
            raise ValueError("未分割出人物，请调整选点或框选范围。")
        return repo, Image.fromarray(mask.numpy().astype(np.uint8) * 255)


def refine(image, mask):
    import torch

    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11))
    values = np.asarray(mask)
    trimap = np.where(
        cv2.erode(values, kernel) > 127, 255, np.where(cv2.dilate(values, kernel) > 127, 128, 0)
    ).astype(np.uint8)
    model, processor = load("matte", MATTE)
    inputs = processor(images=image, trimaps=Image.fromarray(trimap), return_tensors="pt")
    with torch.inference_mode():
        alpha = model(**inputs.to(model.device)).alphas[0, 0, : image.height, : image.width]
    values = np.where(trimap == 128, np.rint(alpha.cpu().numpy() * 255), trimap)
    return Image.fromarray(values.clip(0, 255).astype(np.uint8))
