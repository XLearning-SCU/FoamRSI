<h1 align="center">Preparing FoamRSI</h1>

<p align="center">
  <a href="../README.md">Overview</a> ·
  <a href="#environment">Environment</a> ·
  <a href="#evaluation">Evaluation</a> ·
  <a href="#evolution">Evolution</a> ·
  <a href="#solve-one-case">Solve one case</a>
</p>

Run all commands from the repository root. Complete steps 1–2, then follow **Evaluation** or **Evolution**.

<a id="environment"></a>

## 1. Prepare the Environment

- Linux x86-64, Python 3.10+ and Docker with host networking.
- Use an isolated host. The agent can execute shell commands.

```bash
python -m venv code/.venv
source code/.venv/bin/activate
python -m pip install -e './code[score]'
cp -n code/key.example code/key
chmod 600 code/key
```

## 2. Prepare Data and the Docker Image

[FoamBench](data/test.jsonl) and [tutorials](data/tutorials/) are included. Extract the 248 reference cases and pull the [OpenFOAM 10 image](https://hub.docker.com/r/leoyue123/foamagent) (~8.2 GB).

```bash
tar -xzf code/data/cases.tar.gz -C code/data
docker pull --platform linux/amd64 leoyue123/foamagent@sha256:5c8bd752884b95b45c02d74a4b5e449fbf22aea8fa13a0eb1a40be851350ff1e
```

## Evaluation

In `code/key`, fill in `evaluation.model`, `evaluation.base_url` and `evaluation.api_key`. Use an OpenAI-compatible Chat Completions endpoint with streaming and tool calls.

Prepare reference solutions for **all 110 tasks**. This also covers evolution.

```bash
bash code/run.sh references --workers 4
```

## Evolution

Install [Claude Code](https://code.claude.com/docs/en/setup) and configure `code/key` using the [template](key.example).

- Set `generation_api_key` and the provider model IDs and endpoints in `generation_routes.models`.
- Set `theta.base_url` and `theta.api_key` for Qwen3-Embedding-0.6B.

For evolution, the 36 carefully curated tasks used in the paper are reserved for ongoing research. As an alternative, we provide a subset of [33 tasks](data/evolution_ids.json) from the FoamBench evaluation set to facilitate experimentation with the evolution pipeline.

Skip the reference command if you already prepared all 110 tasks.

```bash
export RSI_CC_BINARY="$(command -v claude)"
bash code/run.sh references --for-evolution --workers 4
```

## Solve one case

For a local case, install the Python dependencies from step 1 and OpenFOAM Foundation 10. Set `OPENAI_API_KEY`, `OPENAI_BASE_URL` and `MODEL` in your shell.

```bash
source /opt/openfoam10/etc/bashrc
python -B harness/solve.py --model "$MODEL" \
  --case code/data/tutorials/primary/Cavity --output code/results/cavity-run \
  "Set the lid velocity to (0.5 0 0) m/s. Run the case and verify the final velocity and pressure fields."
```
