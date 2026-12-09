"""JPEG decoding and image geometry for the CUDA preprocessing path."""
from io import BytesIO

from PIL import Image


def orient_pixels(pixels, orientation):
    if orientation in (5, 6, 7, 8):
        pixels = pixels.transpose(-2, -1)
    if orientation in (3, 4, 7, 8):
        pixels = pixels.flip(-2)
    if orientation in (2, 3, 6, 7):
        pixels = pixels.flip(-1)
    return pixels


def decode_cuda_jpeg(path, device):
    import torch
    from torchvision.io import ImageReadMode, decode_jpeg

    compressed = bytearray(path.read_bytes())
    with Image.open(BytesIO(compressed)) as header:
        orientation = header.getexif().get(274, 1)
    encoded = torch.frombuffer(compressed, dtype=torch.uint8)
    pixels = decode_jpeg(encoded, mode=ImageReadMode.RGB, device=device)
    return orient_pixels(pixels, orientation)


def resize_cuda(image, size, *, upscale=True):
    import torch
    from torch.nn.functional import interpolate

    height, width = image.shape[-2:]
    ratio = min(size[0] / width, size[1] / height)
    if not upscale and ratio >= 1:
        return image
    shape = (max(1, round(height * ratio)), max(1, round(width * ratio)))
    resized = interpolate(image[None].float(), size=shape, mode="bicubic",
                          align_corners=False, antialias=True)[0]
    return resized.round_().clamp_(0, 255).to(torch.uint8)


def cuda_model_input(image, side):
    resized = resize_cuda(image, (side, side))
    height, width = resized.shape[-2:]
    left, top = round((side - width) / 2), round((side - height) / 2)
    canvas = image.new_tensor((124, 116, 104)).view(3, 1, 1).expand(3, side, side).clone()
    canvas[:, top:top + height, left:left + width] = resized
    return canvas.permute(1, 2, 0)

