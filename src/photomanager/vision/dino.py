"""DINOv3 inference and visual similarity grouping."""
from heapq import heapify, heappop, heappush
import sys

from .preprocessing import cuda_model_input, decode_cuda_jpeg

INPUT_SIDE = 256
from .photo_decode import open_photo, RAW_FORMATS

FORMATS = {".jpg", ".jpeg", ".png", ".webp"} | RAW_FORMATS

def select_device(requested):
    import torch

    if requested == "auto":
        return "cuda" if torch.cuda.is_available() else "cpu"
    if requested == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("当前 PyTorch 环境无法使用 CUDA。请使用 CPU 或安装兼容的 CUDA 版 PyTorch。")
    return requested


def load_model(args, device):
    import torch

    from transformers import AutoModel

    model = AutoModel.from_pretrained(args.model, local_files_only=True)
    if model.config.model_type != "dinov3_vit":
        raise ValueError("需要 DINOv3 ViT 模型。")
    return model.eval().to(device), model.config.patch_size


def extract_batch(pixels, model, patch, device, weight):
    import torch

    with torch.inference_mode():
        pixels = pixels.permute(0, 3, 1, 2).to(device, dtype=torch.float32) / 255
        mean = pixels.new_tensor([.485, .456, .406]).view(1, 3, 1, 1)
        std = pixels.new_tensor([.229, .224, .225]).view(1, 3, 1, 1)
        pixels = (pixels - mean) / std
        output = model(pixel_values=pixels)
        pooled = output.pooler_output
        patches = output.last_hidden_state[:, 1 + model.config.num_register_tokens:]
        normalize = torch.nn.functional.normalize
        global_features = normalize(pooled.float())
        patches = patches.transpose(1, 2).reshape(len(pixels), -1, INPUT_SIDE // patch, INPUT_SIDE // patch)
        spatial = torch.nn.functional.adaptive_avg_pool2d(patches.float(), (3, 3))
        spatial = normalize(normalize(spatial, dim=1).flatten(1))
        return torch.cat((global_features * (1 - weight) ** .5,
                          spatial * weight ** .5), dim=1).cpu().numpy()




def describe(paths, args, progress=None, model_loader=load_model):
    import numpy as np
    from PIL import Image, ImageOps
    import torch

    device = select_device(args.device)
    if progress:
        progress(0, len(paths), f"正在准备模型（{device}）")
    model, patch = model_loader(args, device)
    if progress:
        progress(0, len(paths), f"已处理 0 / {len(paths)} 张")
    features, valid, skipped = [], [], []
    gpu_count = cpu_count = 0
    if sys.stdout is not None:
        print(f"DINOv3 on {device} | {len(paths)} images", flush=True)
    for start in range(0, len(paths), args.batch_size):
        images = []
        for path in paths[start:start + args.batch_size]:
            gpu_image = None
            if device == "cuda" and path.suffix.lower() in {".jpg", ".jpeg"}:
                try:
                    gpu_image = decode_cuda_jpeg(path, device)
                except ImportError as error:
                    raise RuntimeError("GPU JPEG 解码需要 CUDA 版 TorchVision，请更新打包环境。") from error
                except torch.OutOfMemoryError:
                    raise
                except (OSError, RuntimeError, ValueError):
                    # Unsupported or malformed JPEGs use the original decoder.
                    pass

            if gpu_image is not None:
                model_input = cuda_model_input(gpu_image, INPUT_SIDE)
                del gpu_image
                gpu_count += 1
            else:
                try:
                    with open_photo(path, preview=True) as source:
                        image = ImageOps.exif_transpose(source).convert("RGB")
                        resized = ImageOps.pad(image, (INPUT_SIDE, INPUT_SIDE), Image.Resampling.LANCZOS,
                                               color=(124, 116, 104))
                except (OSError, ValueError) as error:
                    skipped.append({"file": str(path), "error": str(error)})
                    continue
                model_input = torch.from_numpy(np.array(resized)).to(device)
                cpu_count += 1
            images.append(model_input)
            valid.append(path)
        if not images:
            continue
        pixels = torch.stack(images)
        features.append(extract_batch(pixels, model, patch, device, args.spatial_weight))
        processed = min(start + args.batch_size, len(paths))
        if sys.stdout is not None:
            print(f"{processed}/{len(paths)} scanned", flush=True)
        if progress:
            detail = f"已处理 {processed} / {len(paths)} 张"
            if device == "cuda":
                detail += f" · GPU 预处理 {gpu_count} 张"
                if cpu_count:
                    detail += f" · CPU 预处理 {cpu_count} 张"
            progress(processed, len(paths), detail)
    return valid, np.concatenate(features) if features else None, skipped, device


def pairwise_similarities(features):
    import numpy as np

    similarities = features @ features.T
    np.clip(similarities, -1, 1, out=similarities)
    np.fill_diagonal(similarities, -np.inf)
    return similarities


def cluster_similarities(similarities, threshold, *, group_minimums=None):
    import numpy as np

    members = {i: [i] for i in range(len(similarities))}
    candidates = []
    for i in range(len(similarities)):
        row = similarities[i, i + 1:]
        candidates.extend((-float(row[j]), i, i + 1 + int(j))
                          for j in np.flatnonzero(row >= threshold))
    minimums = {}
    heapify(candidates)
    while candidates and len(members) > 1:
        score, i, j = heappop(candidates)
        if similarities[i, j] != -score:
            continue
        previous = similarities[i].copy()
        members[i].extend(members.pop(j))
        if group_minimums is not None:
            minimums[i] = min(-score, minimums.get(i, 1.0), minimums.pop(j, 1.0))
        similarities[i] = np.minimum(previous, similarities[j])
        similarities[:, i] = similarities[i]
        similarities[j, :] = similarities[:, j] = -np.inf

        # Complete linkage only lowers scores. Keep unchanged heap entries and
        # queue the new score for eligible pairs whose similarity decreased.
        changed = (similarities[i] < previous) & (similarities[i] >= threshold)
        for k in np.flatnonzero(changed):
            left, right = sorted((i, int(k)))
            heappush(candidates, (-float(similarities[i, k]), left, right))
    labels = np.empty(len(similarities), dtype=int)
    for group, indices in enumerate(members.values(), 1):
        labels[indices] = group
        if group_minimums is not None and len(indices) > 1:
            group_minimums[group] = minimums[indices[0]]
    return labels


