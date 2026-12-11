from argparse import Namespace
import hashlib
import sqlite3
from contextlib import closing

from photomanager.storage.paths import cache_dir, model_dir
from .dino import describe, load_model, pairwise_similarities, cluster_similarities
from photomanager.domain.catalog import Group
from photomanager.domain.photo_source import asset_name


class CompositionEngine:
    def __init__(self):
        self.models = {}
        self.cache = cache_dir() / "features.sqlite3"

    @staticmethod
    def model_signature(model=None):
        model = model_dir() if model is None else model
        files = sorted(model.glob("*.safetensors")) + sorted(model.glob("*.json")) + sorted(model.glob("*.bin"))
        return hashlib.sha256(repr([(f.name, f.stat().st_size, f.stat().st_mtime_ns)
                                    for f in files]).encode()).hexdigest()

    def features(self, paths, weight, progress, device="auto"):
        model = model_dir()
        args = Namespace(device=device, model=str(model), batch_size=4, spatial_weight=.5)

        import numpy as np
        # Equal weighting retains both components even for subsequent weights 0 and 1.
        signature = self.model_signature(model)

        def cached(settings, device):
            key = (signature, device)
            if key not in self.models:
                self.models[key] = load_model(settings, device)
            return self.models[key]

        self.cache.parent.mkdir(parents=True, exist_ok=True)
        paths = list(paths)
        keys, vectors, skipped = {}, {}, []
        device = "cache"
        with closing(sqlite3.connect(self.cache)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS features (id TEXT PRIMARY KEY, vector BLOB)")
            for path in paths:
                try:
                    st = path.stat()
                except OSError as error:
                    skipped.append(dict(file=str(path), error=str(error)))
                    continue
                identity = (st.st_dev, st.st_ino, st.st_ctime_ns) if st.st_ino else str(path.resolve())
                key = repr(("v1", signature, identity, st.st_size, st.st_mtime_ns))
                keys[path] = key
                row = db.execute("SELECT vector FROM features WHERE id=?", (key,)).fetchone()
                if row and len(row[0]) == 3840 * 4:
                    vectors[path] = np.frombuffer(row[0], dtype=np.float32)
            missing = [p for p in keys if p not in vectors]
            hits = len(vectors)
            def report(n, total, detail):
                if progress:
                    progress(hits+n, len(paths), f"缓存 {hits} 张 · {detail}")
            report(0, len(missing), f"需提取 {len(missing)} 张")
            if missing:
                valid, fresh, errors, device = describe(missing, args, report, cached)
                skipped.extend(errors)
                if fresh is not None:
                    with db:
                        for path, vector in zip(valid, fresh):
                            vectors[path] = vector
                            db.execute("INSERT OR REPLACE INTO features VALUES (?,?)",
                                       (keys[path], vector.astype(np.float32).tobytes()))
        valid = [p for p in paths if p in vectors]
        if not valid:
            return [], None, skipped, device
        matrix = np.stack([vectors[p] for p in valid])
        split = matrix.shape[1] // 10
        matrix[:, :split] *= (2 * (1-weight)) ** .5
        matrix[:, split:] *= (2 * weight) ** .5
        return valid, matrix, skipped, device

    def cover(self, root, members, progress):
        valid, features, _, _ = self.features([root / name for name in members], .4, progress)
        if features is None:
            raise ValueError("找不到可用于计算封面的照片。")
        center = (features @ features.mean(axis=0)).argmax()
        return asset_name(root, valid[center])

    def group(self, root, paths, threshold, weight, progress, device='auto'):
        import numpy as np

        valid, features, skipped, _ = self.features(paths, weight, progress, device)
        if features is None:
            raise ValueError("没有可以自动分组的照片。")
        progress(len(valid), len(valid), "正在计算分组")
        labels = cluster_similarities(pairwise_similarities(features), threshold)
        result = []
        for label in dict.fromkeys(labels):
            indices = np.flatnonzero(labels == label)
            if len(indices) < 2:
                continue
            vectors = features[indices]
            center = (vectors @ vectors.mean(axis=0)).argmax()
            members = [asset_name(root, valid[i]) for i in indices]
            result.append(Group(f"组 {len(result)+1:03d}", members, members[center]))
        return result, len(skipped)
