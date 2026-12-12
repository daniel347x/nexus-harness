"""Pure node.read text framing and structured archive-list helpers shared by companion readers."""
import json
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
def is_archive_banner(line: str) -> bool:
    """True when one line is exactly the ARCHIVED NODE banner a live miss is answered under."""
    return bool(_ARCHIVE.fullmatch(line))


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


# @beacon[
#   id=workflowy-read@archive_states,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Reads {filename: state} from system.archives.list with detail=full JSON; never parses the compact text listing. Returns {_error: ...} when the call or JSON reply fails.,
# ]
async def archive_states(wf) -> dict[str, str]:
    """Return {archive_filename: state} from system.archives.list(detail='full')."""
    try:
        raw = await wf.call("system", "archives.list", {"detail": "full"})
        data = json.loads(raw) if isinstance(raw, str) else raw
    except Exception as error:  # noqa: BLE001 — archive listing is a report, never a reason to fail
        first = str(error).splitlines()[0] if str(error) else type(error).__name__
        return {"_error": first[:200]}
    if not isinstance(data, dict) or data.get("success") is False or data.get("error"):
        err = data.get("error") if isinstance(data, dict) else raw
        return {"_error": str(err)[:200]}
    files = data.get("files")
    if not isinstance(files, list):
        return {"_error": "archives.list(detail=full) returned no files list"}
    return {
        row["file"]: row["state"]
        for row in files
        if isinstance(row, dict) and isinstance(row.get("file"), str) and isinstance(row.get("state"), str)
    }
