"""What a runtime has installed: each model's installation, as the app lists
them (cached.present), whether a server holds it, and the options that select
it again; and the DFlash2 drafts the Hugging Face cache holds."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .. import assembly, families, models

# The architecture a DFlash2 draft's config.json names, by which a cached
# repository is told for a draft: DFlash2DraftModel, 1 of them so far.
DRAFT_ARCHITECTURE = "DFlash"


def _bytes(record, prefix):
    return sum(
        entry["bytes"]
        for name, entry in record["files"].items()
        if name.startswith(prefix)
    )


def _target_path(record):
    """The target's file, or the folder of its files."""
    targets = [
        entry["path"]
        for name, entry in record["files"].items()
        if name.startswith("target/")
    ]
    if len(targets) == 1:
        return targets[0]
    return os.path.commonpath(targets) if targets else None


def selecting_options(link, record):
    """The serve options whose selection link is `link`, as serve computes
    it (models.selection_link, models.local_selection_link): the source
    options tried until one gives this link, the draft before none. A Hub
    model is named by its ID; a local one by local/FAMILY, with the file or
    folder it came from as --model-dir. None where no options give it."""
    root = link.parent.parent
    target, draft = record["sources"]["target"], record["sources"]["draft"]
    local = target["revision"] is None
    drafts = (draft["repo"], None)
    for draft_model in drafts:
        for language_only in (False, True):
            if local:
                selected = models.local_selection_link(
                    root,
                    Path(target["repo"]),
                    draft_model and Path(draft_model),
                    None,
                    language_only,
                )
                values = {
                    "--model": f"local/{record['family'].lower()}",
                    "--model-dir": target["repo"],
                }
            else:
                selected = models.selection_link(
                    root,
                    record["model"],
                    language_only=language_only,
                    draft_model=draft_model,
                )
                values = {"--model": record["model"]}
            if selected == link:
                if draft_model:
                    values["--draft-model"] = draft_model
                if language_only:
                    values["--language-only"] = True
                return values
    return None


def native_context(link):
    """The context window the model of the assembly at `link` was made
    for: `max_position_embeddings` of its target configuration (the
    assembly's config.json), under text_config for Qwen and Inkling 2, flat
    for Flint, as gguf.model_config writes it from a GGUF's context_length
    and as an MLX release ships it. 262,144 for Qwen3.8-27B. None where the
    configuration does not say."""
    try:
        config = json.loads((Path(link) / "config.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(config, dict):
        return None
    text = config.get("text_config")
    for each in (text if isinstance(text, dict) else {}, config):
        window = each.get("max_position_embeddings")
        if type(window) is int and window > 0:
            return window
    return None


def installed(models_root):
    """The installations under `models_root` whose files are all on this
    Mac, by model then link: dicts of id, family, format, path, bytes,
    draft, resident and the options that select it (None where none do);
    and, from its record, its native context, whether it reasons (the
    record's `reasoning.thinks`; True where the record predates the key,
    as every family Splash serves does) and whether it takes images (a
    vision_format other than none: a --language-only selection is an
    assembly of its own, recorded without one)."""
    entries = []
    for link in models.selection_links(Path(models_root)):
        record = assembly.recorded(link)
        if record is None:
            continue
        if not all(Path(entry["path"]).exists() for entry in record["files"].values()):
            continue
        options = selecting_options(link, record)
        draft = record["sources"]["draft"]["repo"]
        entries.append(
            {
                "id": (options or {}).get("--model", record["model"]),
                "family": record["family"],
                "format": record["target_format"],
                "path": _target_path(record),
                "bytes": _bytes(record, "target/"),
                "draft": draft,
                "draft_bytes": _bytes(record, "draft/"),
                "resident": assembly.is_held(link.resolve()),
                "link": str(link),
                "options": options,
                "context": native_context(link),
                "reasoning": (record.get("reasoning") or {}).get("thinks", True)
                is not False,
                "vision": record["vision_format"] != "none",
            }
        )
    entries.sort(key=lambda entry: (entry["id"], entry["link"]))
    return entries


def hub_cache():
    """The Hugging Face cache, by the Hub's own rule: HF_HUB_CACHE, else
    HF_HOME's hub, else XDG_CACHE_HOME's or ~/.cache's huggingface/hub."""
    if named := os.environ.get("HF_HUB_CACHE"):
        return Path(named).expanduser()
    if home := os.environ.get("HF_HOME"):
        return Path(home).expanduser() / "hub"
    cache = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(cache).expanduser() / "huggingface/hub"


def _size(snapshot):
    total = 0
    for path in snapshot.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            pass
    return total


def drafts(cache=None):
    """The DFlash2 drafts the cache holds: dicts of the repository, its
    newest snapshot and that snapshot's bytes."""
    cache = hub_cache() if cache is None else Path(cache)
    found = []
    for folder in sorted(cache.glob("models--*")):
        snapshots = sorted(
            (path for path in (folder / "snapshots").glob("*") if path.is_dir()),
            key=lambda path: path.stat().st_mtime_ns,
            reverse=True,
        )
        for snapshot in snapshots:
            try:
                config = json.loads((snapshot / "config.json").read_text())
            except (OSError, ValueError):
                continue
            architectures = (
                config.get("architectures") if isinstance(config, dict) else None
            )
            if isinstance(architectures, list) and any(
                isinstance(name, str) and DRAFT_ARCHITECTURE in name
                for name in architectures
            ):
                repo = folder.name.removeprefix("models--").replace("--", "/")
                found.append(
                    {"repo": repo, "path": str(snapshot), "bytes": _size(snapshot)}
                )
            break
    return found


def profiles(entries):
    """A profile for each installed model whose options are known, named
    for its family in lowercase (local/qwen3.8-27b serves as qwen3.8-27b),
    a second of one name numbered."""
    named = {}
    for entry in entries:
        if entry["options"] is None:
            continue
        family = families.named(entry["family"])
        base = (family.name if family else entry["family"]).lower()
        name, number = base, 2
        while name in named:
            name, number = f"{base}-{number}", number + 1
        named[name] = dict(entry["options"])
    return named
