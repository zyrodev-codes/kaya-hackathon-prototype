"""Built-in tools."""

from amber.tools.builtin import action_tools, analysis_tools, control_tools, read_tools, specialist_tools
from amber.tools.registry import ToolRegistry


def register_all(registry: ToolRegistry) -> None:
    read_tools.register(registry)
    specialist_tools.register(registry)
    analysis_tools.register(registry)
    action_tools.register(registry)
    control_tools.register(registry)
