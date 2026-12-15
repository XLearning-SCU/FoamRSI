"""Resolve stable stage names to prompts organized by the paper's two modules."""

from pathlib import Path

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"
PROMPT_FILES = {
    "case_captioning": "Hierarchical_Induction/case_captioning.md",
    "domain_skill_induction": "Hierarchical_Induction/domain_skill_induction.md",
    "general_skill_induction": "Hierarchical_Induction/general_skill_induction.md",
    "skill_alignment": "Hierarchical_Induction/skill_alignment.md",
    "trajectory_reflection": "Dual_level_Evolution/trajectory_reflection.md",
    "successful_trajectory_reflection": "Dual_level_Evolution/successful_trajectory_reflection.md",
    "unresolved_trajectory_reflection": "Dual_level_Evolution/unresolved_trajectory_reflection.md",
    "collaborative_harness_evolution": "Dual_level_Evolution/collaborative_harness_evolution.md",
    "coordinated_consolidation": "Dual_level_Evolution/coordinated_consolidation.md",
    "tool_evolution_contract": "Dual_level_Evolution/tool_evolution_contract.md",
    # Shared CC execution contract, also used during hierarchical induction.
    "cc_contract": "Dual_level_Evolution/cc_contract.md",
}


def prompt_text(name):
    return (PROMPTS / PROMPT_FILES.get(name, name + ".md")).read_text()
