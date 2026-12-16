"""Framework integration producers for AgentTrace.

Each submodule converts one framework's native callback events into
schema-v1 AgentTrace events appended to a configured store:

- ``agenttrace.producers.langchain`` -- ``AgentTraceCallbackHandler``,
  a LangChain callback handler.
- ``agenttrace.producers.crewai`` -- ``AgentTraceCrewListener``, for
  CrewAI step/task callbacks.

Neither submodule requires its framework to be installed at import
time; both accept the plain dict/object shapes the frameworks pass.
"""

from __future__ import annotations

from .crewai import AgentTraceCrewListener
from .langchain import AgentTraceCallbackHandler

__all__ = ["AgentTraceCallbackHandler", "AgentTraceCrewListener"]
