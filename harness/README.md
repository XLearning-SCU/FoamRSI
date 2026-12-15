# FoamRSI skills and tools

## Skills

Start with [Adapt an OpenFOAM case](policy/skills/general.md) for the shared workflow from reference selection to result verification. Use the [domain index](policy/skills/index.md) to choose one of the 12 guides by physics and geometry.

| Domain guide | Example cases |
| --- | --- |
| [Duct, step and shock flows](policy/skills/domain_00.md) | Backward-facing steps, forward steps, wedges and oblique shocks |
| [External aerodynamics](policy/skills/domain_01.md) | Airfoils, road vehicles and wind flow around buildings |
| [Ducts and porous blockages](policy/skills/domain_02.md) | Square bends, angled ducts and Darcy–Forchheimer blockages |
| [Rotor–stator mixing](policy/skills/domain_03.md) | 2D and 3D mixing vessels with a rotating cell zone |
| [Waves, floating bodies and shallow water](policy/skills/domain_04.md) | Tank sloshing, oscillating bodies and shallow flow over a bump |
| [Cavities, channels and rheology](policy/skills/domain_05.md) | Lid-driven cavities, flow past a cylinder and shear-dependent channel flow |
| [Buoyancy, conjugate heat transfer and sprays](policy/skills/domain_06.md) | Natural convection, fluid–solid heat transfer and evaporating sprays |
| [Gravity-driven multiphase free surfaces](policy/skills/domain_07.md) | Dam breaks, tank discharge and submerged bubble expansion |
| [Reacting flows and chemistry](policy/skills/domain_08.md) | Homogeneous ignition, opposed-jet diffusion flames and turbulent combustors |
| [Wall films and cavitating throttles](policy/skills/domain_09.md) | Thin films coupled to a gas region and cavitating flow through a constriction |
| [Mesh generation](policy/skills/domain_10.md) | Wedge extrusion, projected block meshes and meshing from STL surfaces |
| [Multiphase columns, beds and pipes](policy/skills/domain_11.md) | Bubble columns, fluidized beds and vertical pipe flows |

## Agent tools

The agent can call these seven tools alongside Bash.

| Tool | What it does |
| --- | --- |
| [`find_dictionary_entries`](policy/tools/find_dictionary_entries.py) | Find entries by name or path and return their files, paths and literal values. |
| [`set_dictionary_value`](policy/tools/set_dictionary_value.py) | Preview or replace one dictionary value and read it back to verify the edit. |
| [`set_initial_fields`](policy/tools/set_initial_fields.py) | Edit scalar or vector initializers in `system/setFieldsDict`. Run `setFields` to apply them. |
| [`audit_case_changes`](policy/tools/audit_case_changes.py) | Compare case inputs with a reference and flag missing files, unexpected edits or mismatched values. |
| [`check_solver_status`](policy/tools/check_solver_status.py) | Inspect the solver process, log and saved times to check progress against the requested end time. |
| [`validate_simulation`](policy/tools/validate_simulation.py) | Run mesh, runtime and task checks, then report failures and items for review. |
| [`clean_time_directories`](policy/tools/clean_time_directories.py) | Preview or remove selected time directories and logs, or create a clean copy of a completed case. |

[`foam_dictionary.py`](policy/tools/foam_dictionary.py) is a shared parser used by the tools.
