"""The reviewed record of what each tool declares, and what a skill may name (ADR-0071).

``tools.yaml`` records each served tool's declared permissions; the tool's
``ToolSchema`` is still what runs. ``skills.yaml`` is the ceiling for the tools
a curated procedure in ``app/skills`` may name. ``python -m app.permissions
--check`` compares both with the live code; ``--write`` regenerates
``tools.yaml``. Nothing at runtime reads this package.
"""
