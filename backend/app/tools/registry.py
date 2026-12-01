"""Which tools exist, and which ones the model sees in a turn (docs/v4-plan.md §B)."""

from __future__ import annotations

from app.admin.runtime import RuntimeSettings
from app.providers.registry import ModelInfo
from app.tools.base import Tool
from app.tools.catalog import BusinessInfo, LookupProduct
from app.tools.orders import CalculateQuote, GetOrderStatus
from app.tools.tickets import CreateSupportTicket

ALL_TOOLS: tuple[Tool, ...] = (
    BusinessInfo(),
    LookupProduct(),
    GetOrderStatus(),
    CalculateQuote(),
    CreateSupportTicket(),
)
BY_NAME: dict[str, Tool] = {t.name: t for t in ALL_TOOLS}


def tools_for_turn(runtime: RuntimeSettings, model: ModelInfo) -> dict[str, Tool]:
    """The tools offered in this turn: none when tools are switched off or the model can't call them."""
    if not runtime.tools_enabled or not model.tools:
        return {}
    off = set(runtime.disabled_tools)
    return {t.name: t for t in ALL_TOOLS if t.name not in off}
