"""Embedding identities, not widths: equal dimensions do not make spaces compatible."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class VectorSpace:
    name: str
    dimensions: int
    model: str
    provider: str


HOSTED = VectorSpace("pplx-ctx-2048", 2048, "perplexity/pplx-embed-v2-context-9b", "openrouter")
LOCAL = VectorSpace("pplx-local-ctx-1024", 1024, "perplexity-ai/pplx-embed-v2-context-0.6b", "local")
SPACES = {space.name: space for space in (HOSTED, LOCAL)}


# @beacon[
#   id=opc-memory@configured_space,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Resolves an explicit embedding-space name to its model provider and native width; matching dimensions never imply that hosted and standalone local vectors are compatible.,
# ]
def configured_space(cfg=None) -> VectorSpace:
    """Resolve model and width from the named space, never from a dimension match."""
    settings = (cfg or {}).get("embed", {})
    name = settings.get("space", HOSTED.name)
    try:
        space = SPACES[name]
    except (KeyError, TypeError):
        raise ValueError("unknown embedding space") from None
    if settings.get("model", space.model) != space.model:
        raise ValueError("embedding model does not match the named space")
    return space
