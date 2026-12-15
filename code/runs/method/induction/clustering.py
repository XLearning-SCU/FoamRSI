"""Caption embedding and near-neighbor graph clustering; no skill generation."""

import numpy as np
import networkx as nx
from sklearn.metrics import adjusted_rand_score, silhouette_score
from rsi.common import digest, read, write
from rsi.embedding import caption_text, embed

PARAMETERS = {"neighbors": 20, "resolution": 1.8, "temperature": 0.12, "seed": 4}
BOUNDS = (8, 13)
REPRESENTATIVES = {
    "limit": 3,
    "central_count": 1,
    "centrality_penalty": 2.0,
    "nonnegative_distance_margin": True,
}
ALGORITHM_VERSION = "knn-louvain-diverse-representatives-v2"


def cluster_captions(records, vectors):
    dense = np.asarray(vectors, dtype=float)
    if (
        dense.ndim != 2
        or len(dense) != len(records)
        or len(dense) < 8
        or not np.isfinite(dense).all()
    ):
        raise ValueError("Invalid clustering features")
    norms = np.linalg.norm(dense, axis=1, keepdims=True)
    if np.any(norms == 0):
        raise ValueError("Zero embedding")
    dense = dense / norms
    distances = np.maximum(0, 1 - dense @ dense.T)
    np.fill_diagonal(distances, 0)
    graph = nx.Graph()
    graph.add_nodes_from(range(len(records)))
    count = min(PARAMETERS["neighbors"], len(records) - 1)
    for i in range(len(records)):
        neighbors = [int(j) for j in np.argsort(distances[i], kind="stable") if j != i][:count]
        for j in neighbors:
            graph.add_edge(i, j, weight=float(np.exp(-distances[i, j] / PARAMETERS["temperature"])))

    def partition(seed):
        communities = nx.community.louvain_communities(
            graph, weight="weight", resolution=PARAMETERS["resolution"], seed=seed
        )
        groups = sorted([sorted(c) for c in communities], key=lambda c: c[0])
        labels = np.empty(len(records), dtype=int)
        for label, ids in enumerate(groups):
            labels[ids] = label
        return groups, labels

    groups, labels = partition(PARAMETERS["seed"])
    if not BOUNDS[0] <= len(groups) <= BOUNDS[1]:
        raise ValueError("Graph partition outside 8–13 range; inspect before updating parameters")
    clusters = []
    assignments = []
    for label, ids in enumerate(groups):
        center = dense[ids].mean(axis=0)
        central = {i: float(1 - dense[i] @ center / np.linalg.norm(center)) for i in ids}
        ranked = sorted(ids, key=lambda i: (central[i], records[i]["case"]))
        name = f"domain_{label:02d}"
        eligible = []
        for i in ids:
            own = float(np.mean(distances[i, [j for j in ids if j != i]])) if len(ids) > 1 else 0
            other = min(float(np.mean(distances[i, g])) for k, g in enumerate(groups) if k != label)
            if own <= other:
                eligible.append(i)
            assignments.append(
                {
                    "case": records[i]["case"],
                    "cluster": name,
                    "mean_within_cosine_distance": own,
                    "nearest_other_mean_distance": other,
                    "distance_margin": other - own,
                }
            )
        chosen = ranked[: REPRESENTATIVES["central_count"]]
        pool = eligible if REPRESENTATIVES["nonnegative_distance_margin"] else ids
        while len(chosen) < min(REPRESENTATIVES["limit"], len(ids)):
            options = [i for i in pool if i not in chosen]
            if not options:
                break
            chosen.append(
                min(
                    options,
                    key=lambda i: (
                        -(
                            min(distances[i, j] for j in chosen)
                            - REPRESENTATIVES["centrality_penalty"] * central[i]
                        ),
                        records[i]["case"],
                    ),
                )
            )
        clusters.append(
            {
                "id": name,
                "cases": [records[i]["case"] for i in ids],
                "representatives": [records[i]["case"] for i in chosen],
            }
        )
    seed_counts = []
    agreement = []
    for seed in range(5):
        other, lab = partition(seed)
        seed_counts.append(len(other))
        if seed != PARAMETERS["seed"]:
            agreement.append(float(adjusted_rand_score(labels, lab)))
    return {
        "algorithm": "Louvain on symmetric union nearest-neighbor graph",
        "metric": "cosine distance on L2-normalized caption embeddings",
        "networkx_version": nx.__version__,
        "representative_selection": REPRESENTATIVES,
        "selected_parameters": PARAMETERS,
        "cluster_count_range": list(BOUNDS),
        "edge_weight": "exp(-cosine_distance/temperature)",
        "cluster_count_is_fixed": False,
        "selection_note": "Clusters and representatives are selected from the supplied caption embeddings.",
        "metrics": {
            "silhouette_all_cases": float(
                silhouette_score(distances, labels, metric="precomputed")
            ),
            "cluster_counts_seeds_0_to_4": seed_counts,
            "mean_ARI_to_selected_seed": float(np.mean(agreement)),
        },
        "clusters": clusters,
        "unassigned": [],
        "assignments": sorted(assignments, key=lambda r: r["case"]),
    }


def embed_and_cluster(cfg):
    from rsi.evolution import experiment_root, normalize_caption

    out = experiment_root(cfg, True) / "Initial"
    records = [read(p) for p in sorted((out / "Captions").glob("*.json"))]
    if len(records) != 248 or len({r["case"] for r in records}) != 248:
        raise ValueError("Expected 248 distinct captions")
    for row in records:
        normalize_caption(row["caption"])
    texts = [caption_text(r) for r in records]
    cached = out / "Embeddings/vectors.json"
    if cached.exists():
        data = read(cached)
        expected = {
            "model": cfg["embedding_model"],
            "cases": [r["case"] for r in records],
            "texts": texts,
            "caption_hash": digest([r["caption"] for r in records]),
        }
        if any(data.get(k) != v for k, v in expected.items()) or data.get("feature_hash") != digest(
            data["normalized_vectors"]
        ):
            raise ValueError("Cached embeddings do not match captions/model/hash")
        vectors = np.asarray(data["normalized_vectors"], dtype=float)
    else:
        vectors = embed(texts, out / "Embeddings/cache", cfg["embedding_model"])
    feature_hash = digest(vectors.tolist())
    caption_hash = digest([r["caption"] for r in records])
    write(
        out / "Embeddings/vectors.json",
        {
            "model": cfg["embedding_model"],
            "caption_hash": caption_hash,
            "feature_hash": feature_hash,
            "input_fields": ["physics", "solver", "geometry_and_boundaries"],
            "dimensions": vectors.shape[1],
            "cases": [r["case"] for r in records],
            "texts": texts,
            "normalized_vectors": vectors.tolist(),
        },
    )
    identity = digest(
        {
            "caption_hash": caption_hash,
            "feature_hash": feature_hash,
            "model": cfg["embedding_model"],
            "algorithm": ALGORITHM_VERSION,
            "networkx": nx.__version__,
            "parameters": PARAMETERS,
            "bounds": BOUNDS,
            "representatives": REPRESENTATIVES,
        }
    )
    path = out / "Clustering_Results/clusters.json"
    if path.exists() and not cfg.get("replace_clustering", False):
        result = read(path)
        if result.get("identity") != identity:
            raise ValueError(
                "Clustering settings or inputs changed; explicitly replace existing result before rerunning"
            )
    else:
        result = cluster_captions(records, vectors)
        result.update(
            identity=identity,
            caption_hash=caption_hash,
            feature_hash=feature_hash,
            embedding_model=cfg["embedding_model"],
        )
        write(path, result)
    return {
        "output": str(path),
        "captions": len(records),
        "dimensions": vectors.shape[1],
        "clusters": len(result["clusters"]),
        "assigned": len(records) - len(result["unassigned"]),
        "unassigned": len(result["unassigned"]),
        "selected_parameters": result["selected_parameters"],
        "metrics": result["metrics"],
    }
