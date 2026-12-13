"""Optional Open Factory Spec (OFS) v0.1 interop (``pydantic-ai-factory[ofs]``).

Loads and exports ``factory.yaml`` documents with ``x-pydantic-factory:``
extensions while compiling every station worker onto Pydantic AI's native
:class:`pydantic_ai.AgentSpec` / :meth:`pydantic_ai.Agent.from_spec`.
"""

from ._codec import (
    compile_ofs,
    dump_ofs,
    dumps_ofs,
    export_ofs,
    load_ofs,
    loads_ofs,
    parse_ofs,
    parse_ofs_yaml,
)
from ._schema import (
    OFS_VERSION,
    OFSBudget,
    OFSCheckpoint,
    OFSError,
    OFSFactoryExtensions,
    OFSResolutionError,
    OFSRework,
    OFSSpec,
    OFSStation,
    OFSStationExtensions,
    OFSValidationError,
)

__all__ = [
    "OFS_VERSION",
    "OFSBudget",
    "OFSCheckpoint",
    "OFSError",
    "OFSFactoryExtensions",
    "OFSResolutionError",
    "OFSRework",
    "OFSSpec",
    "OFSStation",
    "OFSStationExtensions",
    "OFSValidationError",
    "compile_ofs",
    "dump_ofs",
    "dumps_ofs",
    "export_ofs",
    "load_ofs",
    "loads_ofs",
    "parse_ofs",
    "parse_ofs_yaml",
]
