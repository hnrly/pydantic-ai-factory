"""Optional OFS-inspired single-file YAML manifest codec (``pydantic-ai-factory[ofs]``).

Loads and exports single-file ``factory.yaml`` manifests (``ofs_version: "0.1"``) with
``x-pydantic-factory:`` extensions while compiling every station worker onto Pydantic AI's
native :class:`pydantic_ai.AgentSpec` / :meth:`pydantic_ai.Agent.from_spec`.

This format is inspired by Warp's Open Factory Spec and is not yet wire-compatible with
Warp's multi-file OFS directory layout.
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
