"""Only application identity and capability selection; no execution pipeline."""
from ..agent_profiles import AgentProfile, ToolScope


PROFILE = AgentProfile(
    agent_id="bdbe", label="BDBE 数据助手",
    resource_noun="记录",
    instructions=(
        "Help users search and inspect BDBE metadata and download GenBank files. "
        "Use the available tool schemas and result contracts for supported operations, "
        "parameters and completion criteria. Explain capabilities outside this "
        "assistant's scope without claiming the entire platform lacks them."
    ),
    tool_scope=(ToolScope("piflow-corpus", groups=("bdbe",)),),
)
