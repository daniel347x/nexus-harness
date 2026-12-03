"""Pure node.read text framing shared by the companion's readers."""
import re


_ARCHIVE = re.compile(r"⚠️⚠️⚠️ ARCHIVED NODE(?::.*| · .*)?")
_ELISION = re.compile(
    r"📦 Archive elision: \d+ note (?:body is|bodies are) elided from resident memory; "
    r"\d+ (?:original was|originals were) loaded temporarily for this result\. "
    r"Self/tree sizes count original content, not RAM\."
)


# @beacon[
#   id=workflowy-read@split_node_read,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Splits node.read into archive status name and exact remaining note bytes after only recognized leading archive and elision banners; raw replies and banner-like note content stay untouched.,
# ]
def split_node_read(text: str) -> tuple[bool, str, str]:
    """Return (archived, name, note), preserving the first non-banner line and its remainder.

    Only the ARCHIVED NODE banner establishes archive status: an elision notice
    can describe an archive-inclusive view of a live node. Never skip blank lines,
    remove the note guard, or scan past the name for further banners.
    """
    archived = False
    while True:
        line, _, rest = text.partition("\n")
        if _ARCHIVE.fullmatch(line):
            archived = True
        elif not _ELISION.fullmatch(line):
            return archived, line, rest
        text = rest
