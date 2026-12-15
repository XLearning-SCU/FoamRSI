"""Qwen embedding features, independently cached per text/model/endpoint."""

import os
import time
import numpy as np
from openai import OpenAI, APIConnectionError, APITimeoutError, InternalServerError, RateLimitError
from rsi.common import embedding_credentials, digest, read, write

FIELDS = ("physics", "solver", "geometry_and_boundaries")


def caption_text(record):
    return "\n".join(f"{field}: {record['caption'].get(field, 'unknown')}" for field in FIELDS)


def embed(texts, cache, model="Qwen3-Embedding-0.6B"):
    base, key = embedding_credentials()
    base = os.getenv("RSI_EMBEDDING_BASE_URL", base).rstrip("/").removesuffix("/v1")
    key = os.getenv("RSI_EMBEDDING_API_KEY", key)
    client = OpenAI(base_url=base + "/v1", api_key=key, max_retries=0, timeout=120)
    vectors = []
    last_request = 0.0
    interval = float(os.getenv("RSI_EMBEDDING_INTERVAL_SECONDS", "1.0"))
    try:
        for number, text in enumerate(texts, 1):
            identity = {"model": model, "base": base, "text": text, "encoding_format": "float"}
            path = cache / (digest(identity) + ".json")
            if path.exists():
                row = read(path)
            else:
                # One caption per request avoids provider-dependent batch limits.
                for attempt in range(3):
                    try:
                        wait = max(0, interval - (time.monotonic() - last_request))
                        if wait:
                            time.sleep(wait)
                        last_request = time.monotonic()
                        response = client.embeddings.create(
                            model=model, input=[text], encoding_format="float"
                        )
                        if len(response.data) != 1 or response.data[0].index != 0:
                            raise ValueError("Unexpected embedding response indices")
                        row = {
                            "identity_hash": digest(identity),
                            "model": model,
                            "vector": response.data[0].embedding,
                            "usage": response.usage.model_dump() if response.usage else None,
                        }
                        vector = np.asarray(row["vector"], dtype=float)
                        if (
                            vector.ndim != 1
                            or not np.isfinite(vector).all()
                            or np.linalg.norm(vector) == 0
                        ):
                            raise ValueError("Invalid embedding vector")
                        write(path, row)
                        break
                    except (
                        APIConnectionError,
                        APITimeoutError,
                        InternalServerError,
                        RateLimitError,
                    ) as error:
                        if attempt == 2:
                            raise
                        delay = 60 if isinstance(error, RateLimitError) else attempt + 1
                        print(
                            f"Embedding transient error: {type(error).__name__}; retry in {delay}s",
                            flush=True,
                        )
                        time.sleep(delay)
            if row["identity_hash"] != digest(identity):
                raise ValueError("Embedding cache identity mismatch")
            vectors.append(row["vector"])
            if number % 25 == 0 or number == len(texts):
                print(f"Embeddings: {number}/{len(texts)}", flush=True)
    finally:
        client.close()
    dense = np.asarray(vectors, dtype=float)
    if dense.ndim != 2 or not np.isfinite(dense).all():
        raise ValueError("Invalid/inconsistent embedding dimensions")
    norms = np.linalg.norm(dense, axis=1, keepdims=True)
    if np.any(norms == 0):
        raise ValueError("Zero embedding vector")
    return dense / norms
