"""Reuse verified case captions and embeddings, then recluster; never copy old generated skills."""

import argparse
import shutil
from pathlib import Path
from rsi.common import config, digest, read, write
from rsi.clustering import embed_and_cluster
from rsi.evolution import case_fingerprint, experiment_root, normalize_caption


def validate_reused_inputs(cfg):
    """Validate an explicit reuse manifest before prepare skips caption generation."""
    from rsi.embedding import caption_text

    initial = experiment_root(cfg) / "Initial"
    marker = read(initial / "reuse_inputs.json")
    rows = [read(p) for p in sorted((initial / "Captions").glob("*.json"))]
    cases = Path(cfg["cases"])
    names = sorted(p.name for p in cases.iterdir() if p.is_dir())
    if len(rows) != 248 or [r["case"] for r in rows] != names:
        raise ValueError("Reused caption inventory differs from current cases")
    for row in rows:
        normalize_caption(row["caption"])
        if case_fingerprint(cases / row["case"]) != row["source_hash"]:
            raise ValueError("Case changed since captioning: " + row["case"])
    vectors = read(initial / "Embeddings/vectors.json")
    ch = digest([r["caption"] for r in rows])
    fh = digest(vectors["normalized_vectors"])
    if vectors["cases"] != names or vectors["texts"] != [caption_text(r) for r in rows]:
        raise ValueError("Reused embedding input differs from captions")
    if (
        vectors["model"] != cfg["embedding_model"]
        or vectors["caption_hash"] != ch
        or vectors["feature_hash"] != fh
    ):
        raise ValueError("Reused embedding model or hashes differ")
    cluster = read(initial / "Clustering_Results/clusters.json")
    if (
        marker["caption_hash"] != ch
        or marker["feature_hash"] != fh
        or marker["cluster_identity"] != cluster["identity"]
    ):
        raise ValueError("Reuse manifest differs from current inputs")
    if cluster["caption_hash"] != ch or cluster["feature_hash"] != fh:
        raise ValueError("Reused clustering input hashes differ")
    if sorted(c for g in cluster["clusters"] for c in g["cases"]) != names or cluster.get(
        "unassigned"
    ):
        raise ValueError("Reused clustering inventory differs")
    return {
        "captions": len(rows),
        "reused": True,
        "source": marker["source"],
        "caption_models_preserved": sorted({r["model"] for r in rows}),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="Existing experiment directory")
    parser.add_argument("--experiment", required=True)
    args = parser.parse_args()
    cfg = config() | {"experiment": args.experiment}
    source = args.source.resolve() / "Initial"
    captions = [read(p) for p in sorted((source / "Captions").glob("*.json"))]
    cases = Path(cfg["cases"])
    names = sorted(p.name for p in cases.iterdir() if p.is_dir())
    if len(captions) != 248 or sorted(r["case"] for r in captions) != names:
        raise ValueError("Expected one caption for each of the 248 current cases")
    for row in captions:
        normalize_caption(row["caption"])
        if case_fingerprint(cases / row["case"]) != row["source_hash"]:
            raise ValueError("Case changed since captioning: " + row["case"])
    vectors = read(source / "Embeddings/vectors.json")
    cluster = read(source / "Clustering_Results/clusters.json")
    caption_hash = digest([r["caption"] for r in captions])
    feature_hash = digest(vectors["normalized_vectors"])
    if vectors["cases"] != [r["case"] for r in captions]:
        raise ValueError("Embedding order differs from caption order")
    if vectors["caption_hash"] != caption_hash or cluster["caption_hash"] != caption_hash:
        raise ValueError("Caption hashes differ")
    if vectors["feature_hash"] != feature_hash or cluster["feature_hash"] != feature_hash:
        raise ValueError("Embedding hashes differ")
    if (
        vectors["model"] != cfg["embedding_model"]
        or cluster["embedding_model"] != cfg["embedding_model"]
    ):
        raise ValueError("Embedding model differs")
    assigned = [c for group in cluster["clusters"] for c in group["cases"]]
    if sorted(assigned) != names or cluster.get("unassigned"):
        raise ValueError("Clustering does not assign every case exactly once")
    root = experiment_root(cfg)
    if root.exists():
        raise FileExistsError("Use a new experiment directory: " + str(root))
    root = experiment_root(cfg, True)
    initial = root / "Initial"
    (initial / "Captions").mkdir(parents=True)
    for p in (source / "Captions").glob("*.json"):
        shutil.copy2(p, initial / "Captions" / p.name)
    (initial / "Embeddings").mkdir()
    shutil.copy2(source / "Embeddings/vectors.json", initial / "Embeddings/vectors.json")
    result = embed_and_cluster(cfg)
    cluster = read(initial / "Clustering_Results/clusters.json")
    write(
        initial / "reuse_inputs.json",
        {
            "source": str(source),
            "captions": len(captions),
            "clusters": len(cluster["clusters"]),
            "case_fingerprints_verified": True,
            "caption_hash": caption_hash,
            "feature_hash": feature_hash,
            "cluster_identity": cluster["identity"],
            "caption_models_preserved": sorted({r["model"] for r in captions}),
            "note": "Explicit reuse of existing captions/embeddings; clustering regenerated with FoamRSI parameters. No old skill, policy or generation cache copied.",
        },
    )
    print(root, flush=True)


if __name__ == "__main__":
    main()
