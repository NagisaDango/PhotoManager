"""Rank real photographs against anime screenshots with cached DINOv3 features."""
from photomanager.storage.pilgrimage import MODES


def search_library(catalog, mode):
    members = {name for group in catalog.groups for name in group.members}
    assets = dict.fromkeys([*catalog.assets, *(name for group in catalog.groups for name in group.members)])
    if mode == MODES[0]:
        names = dict.fromkeys([*(group.cover for group in catalog.groups),
                              *(name for name in assets if name not in members)])
    else:
        names = assets
    return {name: catalog.root / name for name in names if (catalog.root / name).is_file()}


def index_snapshot(engine, library):
    photos = {}
    for name, path in library.items():
        try:
            stat = path.stat()
        except OSError:
            continue
        photos[name] = [stat.st_size, stat.st_mtime_ns]
    return {"feature_schema": "dinov3-v1-global", "model": engine.model_signature(), "photos": photos}


def rank(engine, library, screenshots, cancelled, progress, completed):
    import numpy as np

    def report(done, total, detail):
        if cancelled.is_set():
            raise InterruptedError
        progress(detail)

    try:
        report(0, 0, "正在准备实拍特征")
        valid, matrix, _, _ = engine.features(list(library.values()), 0, report)
        reverse = {path: name for name, path in library.items()}
        for index, (key, photo) in enumerate(screenshots, 1):
            report(0, 0, f"正在检索 {index}/{len(screenshots)}")
            _, vector, _, _ = engine.features([photo], 0, report)
            if vector is None:
                completed(key, None)
                continue
            scores = np.clip(matrix @ vector[0], -1, 1) if matrix is not None else []
            order = sorted(range(len(scores)), key=lambda i: (-scores[i], reverse[valid[i]]))
            completed(key, [[reverse[valid[i]], float(scores[i])] for i in order])
    except InterruptedError:
        return
