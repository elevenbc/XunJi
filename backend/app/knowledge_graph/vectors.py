"""Optional offline dense retrieval. Each knowledge DB owns its disposable vector sidecar."""
from contextlib import closing
from functools import lru_cache
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
from threading import RLock

from ..storage.database import DATA_DIR

MODELS = {
    "qwen": ("Qwen/Qwen3-Embedding-0.6B", "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3", 1024),
    "bge": ("BAAI/bge-small-zh-v1.5", "7999e1d3359715c523056ef9478215996d62a620", 512),
}
_lock = RLock()


def model_dir(model):
    return DATA_DIR / "models" / MODELS[model][0].split("/")[-1]


def index_path(db_path):
    path = Path(db_path)
    return path.with_name(path.name + ".vectors.sqlite3")


def configured_model(db_path):
    name = os.getenv("TRIPSTAR_EMBEDDING", "auto").strip().lower()
    if name == "auto":
        return "qwen" if index_path(db_path).is_file() and (model_dir("qwen") / "revision").is_file() else None
    return name if name in MODELS else None


class Encoder:
    def __init__(self, model):
        import torch
        from transformers import AutoModel, AutoTokenizer
        path = model_dir(model)
        repo, revision, self.dim = MODELS[model]
        if (path / "revision").read_text(encoding="utf-8-sig").strip() != revision:
            raise ValueError("Model revision mismatch")
        self.model = model
        self.version = f"{repo}@{revision}:v1"
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self.tokenizer = AutoTokenizer.from_pretrained(
            path, local_files_only=True, padding_side="left" if model == "qwen" else "right")
        self.net = AutoModel.from_pretrained(
            path, local_files_only=True, use_safetensors=True,
            dtype=torch.float16 if self.device == "cuda" else torch.float32,
        ).eval().to(self.device)

    def encode(self, texts, *, query=False):
        import numpy as np
        import torch
        if query:
            prefix = ("Instruct: Given a travel request, retrieve tourist attractions matching the "
                      "traveler's interests and desired activities.\nQuery: " if self.model == "qwen"
                      else "为这个句子生成表示以用于检索相关文章：")
            texts = [prefix + s for s in texts]
        batches = []
        with torch.inference_mode():
            for i in range(0, len(texts), 32):
                tokens = self.tokenizer(texts[i:i+32], padding=True, truncation=True,
                                        max_length=512, return_tensors="pt").to(self.device)
                opts = {"use_cache": False} if self.model == "qwen" else {}
                states = self.net(**tokens, **opts).last_hidden_state
                pooled = states[:, -1 if self.model == "qwen" else 0].float()
                batches.append(torch.nn.functional.normalize(pooled, dim=1).cpu().numpy())
        result = np.concatenate(batches).astype("<f4", copy=False)
        if (result.shape != (len(texts), self.dim) or not np.isfinite(result).all()
                or not np.allclose(np.linalg.norm(result, axis=1), 1, atol=.001)):
            raise ValueError("Invalid embeddings")
        return result


@lru_cache(maxsize=2)
def encoder(model):
    return Encoder(model)


def documents(db_path, city, docs, model, *, prune=False):
    """Use content and model revision to invalidate stale vectors. Only full rebuilds can prune."""
    import numpy as np
    with _lock, closing(sqlite3.connect(index_path(db_path))) as conn:
        enc = encoder(model)
        conn.execute("""CREATE TABLE IF NOT EXISTS vectors (
            model TEXT, city TEXT, poi_key TEXT, digest TEXT, vec BLOB,
            PRIMARY KEY(model,city,poi_key))""")
        existing = {k: (h, v) for k, h, v in conn.execute(
            "SELECT poi_key,digest,vec FROM vectors WHERE model=? AND city=?", (model, city))}
        hashes = {k: sha256((enc.version + "\0" + text).encode()).hexdigest() for k, text in docs.items()}
        vectors = {}
        for k, h in hashes.items():
            old, blob = existing.get(k, (None, b""))
            if old == h and len(blob) == enc.dim * 4:
                v = np.frombuffer(blob, dtype="<f4")
                if np.isfinite(v).all() and abs(np.dot(v, v) - 1) < .001:
                    vectors[k] = v
        missing = [k for k in docs if k not in vectors]
        if missing:
            vectors.update(zip(missing, enc.encode([docs[k] for k in missing]), strict=True))
            conn.executemany("INSERT OR REPLACE INTO vectors VALUES (?,?,?,?,?)", [
                (model, city, k, hashes[k], vectors[k].tobytes()) for k in missing])
        if prune:
            conn.executemany("DELETE FROM vectors WHERE model=? AND city=? AND poi_key=?",
                             [(model, city, k) for k in existing.keys() - docs.keys()])
        conn.commit()
        return np.stack([vectors[k] for k in docs]), len(missing)


def similarities(db_path, city, docs, query, model):
    with _lock:
        matrix, _ = documents(db_path, city, docs, model)
        vector = encoder(model).encode([query], query=True)[0]
        return dict(zip(docs, (matrix @ vector).tolist(), strict=True))
