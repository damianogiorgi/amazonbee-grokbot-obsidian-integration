"""Strands Agent wiring (one fresh agent per item, no shared memory between items)."""
import logging
from typing import Any, Callable

from .config import Settings
from .models import Decision
from .profile import load_profile
from .prompts import build_user_prompt
from .tools import ItemContext, build_tools

log = logging.getLogger(__name__)

AgentFactory = Callable[[Settings, list], Any]


class ItemExportFailed(RuntimeError):
    pass


def bedrock_model_kwargs(settings: Settings) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "model_id": settings.bedrock_model_id,
        "region_name": settings.aws_region,
        "max_tokens": settings.bedrock_max_tokens,
    }
    if settings.bedrock_project_id:
        # Converse and ConverseStream take the project in the request body (projectIdentifier).
        # Strands merges additional_args into the top level of the Converse request.
        kwargs["additional_args"] = {"projectIdentifier": settings.bedrock_project_id}
    return kwargs


def build_model(settings: Settings):
    from strands.models import BedrockModel
    return BedrockModel(**bedrock_model_kwargs(settings))


def default_agent_factory(settings: Settings, tools: list):
    from strands import Agent
    from strands.tools.registry import ToolRegistry

    system_prompt = load_profile(settings.profile_path).system_prompt
    # Only the explicit read-only tool list: do not import or watch ./tools.
    # strands-agents 1.69 still stats cwd/tools inside initialize_tools even when
    # load_tools_from_directory is False, and Path.exists raises
    # [Errno 13] Permission denied: '/root/tools' under `sudo -u beebot` from /root.
    original_get_tools_dirs = ToolRegistry.get_tools_dirs
    ToolRegistry.get_tools_dirs = lambda self: []
    try:
        return Agent(model=build_model(settings), tools=tools, system_prompt=system_prompt,
                     callback_handler=None,  # never print model output or transcripts to stdout or the journal
                     load_tools_from_directory=False)
    finally:
        ToolRegistry.get_tools_dirs = original_get_tools_dirs


def classify_and_export(ctx: ItemContext, settings: Settings,
                        agent_factory: AgentFactory = default_agent_factory, attempts: int = 2) -> Decision:
    for attempt in range(1, attempts + 1):
        agent = agent_factory(settings, build_tools(ctx))
        agent(build_user_prompt(ctx.item.item_type.value, ctx.item.item_id),
              limits={"turns": settings.agent_max_turns})
        if ctx.fatal_error is not None:
            raise ItemExportFailed(f"{ctx.item.key}: {ctx.fatal_error}") from ctx.fatal_error
        if ctx.decision is not None:
            return ctx.decision
        log.warning("%s: model made no decision (attempt %d)", ctx.item.key, attempt)
    ctx.decision = Decision("no_decision", None, "model_made_no_decision")  # fail-closed
    return ctx.decision
