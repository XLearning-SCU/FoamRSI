<h1 align="center">FoamRSI</h1>

<p align="center">
  <strong>Dual-level Harness Evolution for Agentic CFD Simulation in OpenFOAM</strong>
</p>

<p align="center">
  <a href="https://arxiv.org/abs/2612.23954"><img src="https://img.shields.io/badge/arXiv-2612.23954-b31b1b.svg" alt="arXiv: 2612.23954"></a>
  <a href="code/prepare.md"><img src="https://img.shields.io/badge/Setup-Preparation_Guide-2563eb.svg" alt="Preparation guide"></a>
  <a href="harness/"><img src="https://img.shields.io/badge/Harness-Skills_and_Tools-f4c430.svg" alt="Skills and tools"></a>
</p>

## 🔍 Overview

**FoamRSI** adapts general harnesses to computational fluid dynamics (CFD) scenarios through recursive self-improvement (RSI). It progressively develops CFD-oriented harnesses by simultaneously evolving skills and agent tools.

![Hierarchical skill induction and dual-level recursive evolution in FoamRSI.](images/foamrsi-overview.png)

- **Hierarchical Skill Induction** generates case captions using an LLM and clusters 248 reference cases using caption embeddings and Louvain community detection. It then distills domain skills from each cluster and induces shared software knowledge into a general skill.
- **Dual-level Recursive Evolution** reflects on successful and failed execution trajectories to refine skills and develop reusable tools. A coordination agent aligns the evolved skills and tools before subsequent execution, ensuring consistency between skill instructions and tool interfaces.

## ⚡ Quick Start

The [harness](harness/) is ready to evaluate without running evolution. Check its files from the repository root with Python 3.10 or later. This check runs offline.

```bash
python -B harness/evaluate.py --verify-only
```

Follow the [preparation guide](code/prepare.md) to install dependencies, pull the OpenFOAM 10 image and generate reference solutions. For a single simulation on a local OpenFOAM installation, see [Solve one case](code/prepare.md#solve-one-case).

## 🧰 Harness

During evaluation, we keep the [general skill](harness/policy/skills/general.md), [domain skills](harness/policy/skills/index.md), and [evolved tools](harness/policy/tools/) fixed throughout task execution. We extend mini-SWE-agent to support these tools alongside its existing Bash interface. For example, in a lid-driven cavity simulation, the agent can use `set_dictionary_value` to update the lid velocity in `0/U`, run the solver through Bash and use `check_solver_status` to verify that the solver reached the requested end time. We used GPT-6.2-Astra to organize the instructions and tool code for readability.

<a id="evaluation"></a>

## 🧪 Evaluation

[FoamBench](code/data/test.jsonl) comprises 110 simulation tasks across diverse physical scenarios, such as thermal convection, combustion, multiphase flow and supersonic flow. Configure one model in the `evaluation` section of `code/key` to evaluate the released harness on all 110 tasks.

```bash
python -B harness/evaluate.py --run-id run_01 --workers 4
```

A task passes when the simulation passes runtime validation and the normalized mean squared error against the reference fields is below 0.1. Read the aggregate results in `code/results/rsi/current/evaluations/run_01/summary.json`. Use a new run ID for each repetition.

## 🛠️ Harness Evolution

During the evolution process, we employ Qwen3.8-Max, GLM-5.3, and [DeepSeek-V4.1-Flash-1017](https://api-docs.deepseek.com/news/news261017/) to generate trajectories. We use DeepSeek-V4.1-Flash-1017 within Claude Code for reflection, evolution, and coordination.

Follow the [evolution setup](code/prepare.md#evolution) and use the same experiment name for hierarchical skill induction and all four evolution iterations.

```bash
bash code/runs/hierarchical_induction.sh --experiment foamrsi_run
bash code/runs/dual_level_evolution.sh --experiment foamrsi_run
```

The initial harness and its four updates appear under `code/results/rsi/current/iteration_0` through `iteration_4`.

## 🙏 Acknowledgements

The bundled mini-SWE-agent retains its [MIT license](code/src/minisweagent/LICENSE.md) and [source records](code/src/minisweagent/provenance.json).

FoamBench tasks, reference cases and OpenFOAM tutorials retain their upstream terms. Docker images, model services and Claude Code are obtained separately under their providers' terms. This release grants no additional project license.

## 📖 Citation

If you find FoamRSI useful, please cite our [paper](https://arxiv.org/abs/2612.23954).

```bibtex
@article{li2026foamrsi,
  title={FoamRSI: Dual-level Harness Evolution for Agentic CFD Simulation in OpenFOAM},
  author={Haobin Li and Zhichao Huang and Liang Jiang and Zhenyu Huang and Mouxing Yang and Xi Peng},
  journal={arXiv preprint arXiv:2612.23954},
  year={2026}
}
```
