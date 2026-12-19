#!/usr/bin/env python3
"""Behavioural proof that the local Hermes divergences survive in this tree.

The four features below are not part of the Iskra rebrand — they are local
Hermes commits replayed on top of every upstream merge. A merge that silently
drops one of them still compiles, so assert behaviour, not file contents.

    python scripts/verify_iskra_divergences.py

Uses a throwaway ISKRA_HOME; never reads or writes the live profile.
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def check_routing_index() -> str:
    home = pathlib.Path(tempfile.mkdtemp(prefix="iskra-verify-"))
    skills = home / "skills"
    skills.mkdir()
    (home / "routes.md").write_text("# ROUTES {platform} {skills_dir}\n- a -> b\n", encoding="utf-8")
    (home / "routes-tg.md").write_text("# TG ROUTES {platform}\n", encoding="utf-8")
    (home / "config.yaml").write_text(
        "skills:\n"
        f"  index_file: {home}/routes.md\n"
        "  index_file_by_platform:\n"
        f"    telegram: {home}/routes-tg.md\n"
    )
    os.environ["ISKRA_HOME"] = str(home)

    from agent import prompt_builder as pb

    per_platform = pb._routing_index_text("telegram")
    assert per_platform == "# TG ROUTES telegram", per_platform
    default = pb._routing_index_text(None)
    assert default and "{skills_dir}" not in default and "ROUTES" in default, default

    # An unreadable file must fall back to the generated index, never blank it.
    (home / "routes.md").unlink()
    assert pb._routing_index_text(None) is None
    return "skills.index_file routing table"


def check_plan_usage() -> str:
    import gateway.provider_usage as pu

    def _stub_plan_usage(provider: str | None, model: str | None = None,
                         base_url: str | None = None) -> str:
        return f"{provider}:31% used" if provider else ""

    pu.plan_usage_text = _stub_plan_usage  # ty: ignore[invalid-assignment]  # test stub: swapping the module function
    from gateway.runtime_footer import format_runtime_footer

    line = format_runtime_footer(
        model="m", context_length=1000, context_tokens=250,
        provider="opencode-go", fields=["model", "context_pct", "plan_usage"],
    )
    assert "25%" in line and "opencode-go:31% used" in line, line
    return f"runtime footer plan_usage ({line})"


def check_timestamps() -> str:
    from gateway.message_timestamps import render_user_content_with_timestamp as render

    assert render("hello", 1700000000, style="epoch", position="suffix") == "hello\n1700000000"
    assert render("hello", 1700000000, style="epoch_bracket") == "[1700000000] hello", "epoch_bracket style"
    assert render("hello", 1700000000, style="iso").startswith("2023-11-14")
    return "message_timestamps epoch/suffix + low-token styles"


def main() -> int:
    checks = (check_routing_index, check_plan_usage, check_timestamps)
    failed = 0
    for check in checks:
        try:
            print(f"OK   {check()}")
        except Exception as e:
            failed += 1
            print(f"FAIL {check.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(checks) - failed}/{len(checks)} divergences present")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
