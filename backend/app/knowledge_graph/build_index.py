"""Run from backend with python -m app.knowledge_graph.build_index --download qwen [bge]."""
import argparse
from pathlib import Path
from time import perf_counter

from ..storage.database import get_default_db_path
from ..storage.knowledge_repository import KnowledgeRepository
from .hybrid import document
from .vectors import MODELS, documents, encoder, model_dir


def download(model):
    from huggingface_hub import snapshot_download
    repo, revision, _ = MODELS[model]
    folder = model_dir(model)
    snapshot_download(repo, revision=revision, local_dir=folder, allow_patterns=[
        "model.safetensors", "config.json", "tokenizer_config.json", "tokenizer.json",
        "special_tokens_map.json", "vocab.txt"])
    (folder / "revision").write_text(revision, encoding="utf8")


def build(repo, model):
    start = perf_counter()
    enc = encoder(model)
    total = changed = 0
    for row in repo.list_cities_summary():
        city = row["city"]
        docs = {p["poi_key"]: document(p) for p in repo.list_pois(city, limit=-1)}
        if docs:
            _, count = documents(repo.db_path, city, docs, model, prune=True)
            total += len(docs)
            changed += count
    print(model, enc.device, enc.dim, "rows", total, "encoded", changed,
          "seconds", round(perf_counter()-start, 2), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", choices=MODELS, nargs="+")
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--db", type=Path, default=get_default_db_path())
    args = parser.parse_args()
    for name in args.models:
        if args.download:
            download(name)
        build(KnowledgeRepository(args.db, read_only=True), name)
